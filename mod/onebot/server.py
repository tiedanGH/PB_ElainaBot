"""OneBot v11 正向 WebSocket 端点(Overflow 作为客户端连进来)。

  · 独立端口、只监听 127.0.0.1;每个机器人一条连接,地址 ``ws://127.0.0.1:<端口>/onebot/<appid>``,
    token 经 ``Authorization: Bearer`` 或 ``?access_token=`` 校验(Overflow 两种都发);同一 appid 的新连接顶替旧连接
  · 只接受本插件服务的机器人,且该机器人必须配置了 robot_qq:Overflow 把 get_login_info 的 user_id 当作 bot 账号,
    启动序列里任何一步出错它会直接关掉 Mirai Console,所以宁可在握手时拒绝,也不返回残缺的数据
  · 不推 heartbeat / lifecycle 元事件:Overflow 收到即丢,存活检测靠 WebSocket 的 ping/pong(aiohttp 自动应答)
  · Overflow 同一时间只允许一个请求在途、每个请求 10 秒超时,所以每个 action 都要尽快应答;发消息类 action
    先分配整数 message_id 立即应答,转换、审核与发送放到后台(见 onebot/actions.py)
  · Overflow 在收到最后一个 get_group_member_list 的应答之前还没把 bot 注册好,这期间推来的事件会被它永久搁置,
    所以连接后要等启动序列走完(再留一点余量)才推事件;断线重连时 Overflow 不重走启动序列,按超时直接放行

服务器的 runner 与连接都挂在 state.persistent() 上:热重载时旧模块先关端口,新模块启动前也会先关掉残留实例。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import time

from aiohttp import WSMsgType, web

from .. import config, framework, state

HOST = '127.0.0.1'
_MAX_MSG = 64 * 1024 * 1024          # PB 的 base64 图片可能很大
_READY_DELAY = 1.5                   # 启动序列走完后再等这么久才推事件
_RECONNECT_GRACE = 3.0               # 连上后这么久没开始启动序列,按断线重连处理
_SEQUENCE_TIMEOUT = 20.0             # 启动序列迟迟走不完时的兜底


class Connection:
    def __init__(self, appid: str, ws: web.WebSocketResponse, self_id: int, remote: str):
        self.appid = appid
        self.ws = ws
        self.self_id = self_id
        self.remote = remote
        self.connected_at = time.time()
        self.ready_at = time.monotonic() + _RECONNECT_GRACE
        self.pending_groups: set[int] | None = None
        self.lock = asyncio.Lock()
        self.actions = 0
        self.events = 0
        self.tasks: set[asyncio.Task] = set()

    @property
    def closed(self) -> bool:
        return self.ws.closed

    def ready(self) -> bool:
        return not self.closed and time.monotonic() >= self.ready_at

    def sequence_started(self) -> None:
        self.ready_at = time.monotonic() + _SEQUENCE_TIMEOUT

    def sequence_groups(self, group_ids) -> None:
        self.pending_groups = set(group_ids)
        if not self.pending_groups:
            self.ready_at = time.monotonic() + _READY_DELAY

    def member_list_sent(self, group_id: int) -> None:
        if self.pending_groups is None:
            return
        self.pending_groups.discard(group_id)
        if not self.pending_groups:
            self.ready_at = time.monotonic() + _READY_DELAY

    async def wait_ready(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not self.ready():
            if self.closed or time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.1)
        return True

    async def send(self, obj: dict) -> bool:
        if self.closed:
            return False
        try:
            async with self.lock:
                await self.ws.send_str(json.dumps(obj, ensure_ascii=False))
            return True
        except Exception as e:
            framework.log.warning(f'[OneBot] 发送到 Overflow 失败：{type(e).__name__}: {e}')
            return False

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task


def _conns() -> dict[str, Connection]:
    return state.slot('onebot_conns', dict)


def get(appid: str) -> Connection | None:
    conn = _conns().get(str(appid))
    return conn if conn is not None and not conn.closed else None


def connected(appid: str) -> bool:
    return get(appid) is not None


def self_id(appid: str) -> int:
    conn = get(appid)
    if conn is not None:
        return conn.self_id
    qq = framework.robot_qq(appid)
    return int(qq) if qq else 0


def status() -> dict:
    persist = state.persistent()
    info = dict(getattr(persist, 'onebot_status', None) or {})
    info['connections'] = {a: {'connected_at': c.connected_at, 'remote': c.remote, 'ready': c.ready(),
                               'actions': c.actions, 'events': c.events}
                           for a, c in _conns().items() if not c.closed}
    return info


async def push_event(appid: str, event: dict) -> bool:
    """推一个事件给 Overflow;连接还在启动序列里时最多等几秒。事件里不能有 echo 字段(Overflow 据此认应答)。"""
    conn = get(appid)
    if conn is None or not await conn.wait_ready(8.0):
        return False
    event = {k: v for k, v in event.items() if k != 'echo'}
    event.setdefault('time', int(time.time()))
    ok = await conn.send(event)
    if ok:
        conn.events += 1
    return ok


def _token_ok(request: web.Request) -> bool:
    token = str(config.get()['onebot_token'] or '')
    if not token:
        return False
    given = ''
    auth = request.headers.get('Authorization', '')
    if auth.lower().startswith('bearer '):
        given = auth[7:].strip()
    elif auth.lower().startswith('token '):
        given = auth[6:].strip()
    if not given:
        given = request.query.get('access_token', '')
    return hmac.compare_digest(given.encode(), token.encode())


async def _handle_ws(request: web.Request) -> web.StreamResponse:
    from . import actions
    appid = request.match_info.get('appid', '')
    if not _token_ok(request):
        framework.log.warning(f'[OneBot] 拒绝连接：token 不正确（{request.remote}）')
        raise web.HTTPUnauthorized(text='invalid token')
    if not framework.is_served(appid):
        framework.log.warning(f'[OneBot] 拒绝连接：机器人 {appid} 没有绑定到本插件')
        raise web.HTTPForbidden(text='appid not served by this plugin')
    qq = framework.robot_qq(appid)
    if not qq:
        framework.log.warning(f'[OneBot] 拒绝连接：机器人 {appid} 没有配置 robot_qq')
        raise web.HTTPForbidden(text='robot_qq not configured')
    ws = web.WebSocketResponse(autoping=True, heartbeat=None, max_msg_size=_MAX_MSG)
    await ws.prepare(request)
    conn = Connection(appid, ws, int(qq), str(request.remote or ''))
    old = _conns().get(appid)
    _conns()[appid] = conn
    if old is not None and not old.closed:
        framework.log.info(f'[OneBot] 机器人 {appid} 的新连接顶替旧连接')
        await old.ws.close(code=1000, message=b'replaced')
    framework.log.info(f'[OneBot] Overflow 已连接：机器人 {appid}（self_id {qq}）')
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(data, dict) or 'action' not in data:
                continue
            conn.actions += 1
            conn.spawn(actions.respond(conn, data))
    finally:
        # 已收下的发送请求在后台照常走完(转换、审核、发送),不随连接断开取消
        if _conns().get(appid) is conn:
            _conns().pop(appid, None)
        framework.log.info(f'[OneBot] Overflow 断开：机器人 {appid}')
    return ws


def _build_app() -> web.Application:
    app = web.Application(client_max_size=_MAX_MSG)
    app.router.add_get('/onebot/{appid}', _handle_ws)
    return app


async def stop() -> None:
    persist = state.persistent()
    for conn in list(_conns().values()):
        try:
            await conn.ws.close(code=1001, message=b'plugin unloading')
        except Exception:
            pass
    _conns().clear()
    runner = getattr(persist, 'onebot_runner', None)
    persist.onebot_runner = None
    if runner is not None:
        try:
            await runner.cleanup()
        except Exception as e:
            framework.log.warning(f'[OneBot] 关闭端点出错: {e}')
    persist.onebot_status = {'running': False}


async def start() -> None:
    """按当前配置启动(会先关掉已有实例)。"""
    await stop()
    cfg = config.get()
    port = int(cfg['onebot_port'])
    runner = web.AppRunner(_build_app(), access_log=None)
    persist = state.persistent()
    try:
        await runner.setup()
        await web.TCPSite(runner, HOST, port).start()
    except Exception as e:
        try:
            await runner.cleanup()
        except Exception:
            pass
        persist.onebot_status = {'running': False, 'host': HOST, 'port': port, 'error': str(e)}
        framework.report(f'PB 桥接的 OneBot 端点启动失败（{HOST}:{port}）：{e}')
        return
    persist.onebot_runner = runner
    persist.onebot_status = {'running': True, 'host': HOST, 'port': port}
    framework.log.info(f'[OneBot] 端点已启动：ws://{HOST}:{port}/onebot/<appid>')


def url_for(appid: str) -> str:
    return f'ws://{HOST}:{int(config.get()["onebot_port"])}/onebot/{appid}'
