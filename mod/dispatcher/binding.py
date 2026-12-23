"""用户自助绑定(/绑定 <QQ 号>):用验证接口核对通过后写入绑定表。

绑定就是权限(PB 按 QQ 号认管理员、存数据),所以没有得到明确的「一致」结论时一律不绑定:
  · 验证接口比对 openid 与 QQ 号两边的头像。默认头像的账号互相都算一致,不存在的 QQ 号也按默认头像处理,
    所以判为一致后,再用一个不存在的 openid 查同一个 QQ 号:仍然一致就说明这个号没有自己的头像,结论不可信
  · 已绑定的用户不能自行改绑,被占用的 QQ 号不能再绑;受保护的 QQ 号与机器人自己的 QQ 号只能在面板绑定
  · 每人每天验证不通过的次数有上限,同一个人的上一次验证没有完成时不开始下一次

核对时 appid、该用户的 openid 与所填 QQ 号会发给第三方接口,只在用户自己发送 /绑定 <QQ 号> 时发生
(红线 7 唯一的例外)。
"""

from __future__ import annotations

import json

from .. import config, framework, prompts, state, store

API_URL = 'https://xiaodi.ykxbl.top/Api/qqidpd.php'
DAILY_LIMIT = 5
_TIMEOUT = 10.0
_MAX_BODY = 64 * 1024
_NOBODY = '0' * 32          # 不存在的 openid,平台给它的头像是默认头像
_RESULTS = {'成功': True, '失败': False}


class ServiceError(Exception):
    """验证接口没有给出结论(网络异常、返回异常)。"""


async def ask(appid: str, openid: str, qq: str) -> bool:
    """请求验证接口:这个 openid 与 QQ 号是否一致。"""
    import aiohttp
    params = {'appid': appid, 'openid': openid, 'qq': qq}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_TIMEOUT)) as session:
            async with session.get(API_URL, params=params, allow_redirects=False) as resp:
                if resp.status != 200:
                    raise ServiceError(f'HTTP {resp.status}')
                body = bytearray()
                async for chunk in resp.content.iter_chunked(8192):
                    body += chunk
                    if len(body) > _MAX_BODY:
                        raise ServiceError('返回内容过长')
        data = json.loads(bytes(body))
    except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as e:
        raise ServiceError(type(e).__name__) from None
    data = data if isinstance(data, dict) else {}
    result = _RESULTS.get(str(data.get('结果'))) if data.get('状态') is True else None
    if result is None:
        raise ServiceError(f'返回异常：{str(data.get("结果"))[:80]}')
    return result


async def verify(appid: str, openid: str, qq: str) -> str:
    """ok 一致 / mismatch 不一致 / unclear 这个 QQ 号没有自己的头像,无法判断。"""
    if not await ask(appid, openid, qq):
        return 'mismatch'
    return 'unclear' if await ask(appid, _NOBODY, qq) else 'ok'


def _command_button(text: str, command: str) -> list:
    """官方的指令按钮:点击后在输入框填入 @bot 与指令,由用户发送。"""
    return [[{'text': text, 'data': command, 'type': 2, 'style': 1}]]


def button() -> list:
    """绑定按钮,QQ 号由用户补上。"""
    return _command_button(prompts.BIND_BUTTON, '/绑定 ')


def need_bind() -> tuple[str, list]:
    """未绑定的用户发 PB 指令时的提示与按钮。"""
    if config.get()['self_bind']:
        return prompts.NEED_BIND, button()
    return prompts.NEED_BIND_ADMIN, []


def _failures() -> dict:
    """今天各用户验证不通过的次数,跨天清零。"""
    box = state.slot('bind_failures', dict)
    if box.get('day') != store.today():
        box.clear()
        box.update(day=store.today(), counts={})
    return box['counts']


def _current(snap) -> dict | None:
    return store.user_for_event(snap.appid, snap.user_openid, snap.union_openid, 'group' if snap.is_group else 'private')


async def bind(snap, qq: str) -> tuple[str, list]:
    """处理 /绑定,qq 是指令后面的内容;返回 (固定提示, 按钮)。"""
    if _current(snap) is not None:
        return prompts.BIND_ALREADY, []
    appid, openid, cfg = snap.appid, snap.user_openid, config.get()
    store.note_unbound(appid, openid, snap.nickname, snap.group_openid if snap.is_group else '', snap.union_openid)
    if not cfg['self_bind']:
        return prompts.NEED_BIND_ADMIN, []
    if not store.QQ_RE.match(qq):
        return prompts.BIND_USAGE, button()
    if qq in cfg['protected_qq'] or qq == framework.robot_qq(appid):
        return prompts.BIND_PROTECTED, []
    if store.user_by_qq(appid, qq) is not None:
        return prompts.BIND_TAKEN, []
    key, failures, running = (appid, openid), _failures(), state.slot('bind_running', set)
    if key in running:
        return prompts.BIND_RUNNING, []
    if failures.get(key, 0) >= DAILY_LIMIT:
        return prompts.BIND_LIMITED, []
    running.add(key)
    try:
        result = await verify(appid, openid, qq)
    except ServiceError as e:
        framework.log.warning(f'[绑定] 验证接口没有给出结论：{e}')
        return prompts.BIND_UNAVAILABLE, []
    finally:
        running.discard(key)
    if result != 'ok':
        failures[key] = failures.get(key, 0) + 1
        return (prompts.BIND_MISMATCH if result == 'mismatch' else prompts.BIND_UNCLEAR), button()
    if _current(snap) is not None:      # 验证期间已在面板或另一个场景绑定
        return prompts.BIND_ALREADY, []
    ok, err = store.bind_user(appid, openid, qq, union_openid=snap.union_openid, nickname=snap.nickname, source='self')
    if not ok:
        framework.log.warning(f'[绑定] 用户 {openid} 自助绑定失败：{err}')
        return prompts.BIND_TAKEN, []
    framework.log.info(f'[绑定] 用户 {openid} 自助绑定到 QQ 号 {qq}')
    return prompts.BIND_OK, _command_button(prompts.PROFILE_BUTTON, '/pb profile')
