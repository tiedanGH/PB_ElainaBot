"""pytest 工装:用 ElainaBot 框架的真实 core 包载入插件,数据全部落在临时沙箱。

  · 真实组件:Event 解析(core.message.event)、@handler / @interceptor 装饰器、web_pages 注册表、Hook 管理器
  · 假组件:core.application(FakeApp:机器人、插件绑定、中央模块)、机器人的 sender、中央 LLM、图床
  · 长图用 Pillow 自带的西文字体排版,不依赖系统装了什么字体(中文画成方框,不影响折行与分页)
  · 插件按框架 _import_plugin 的方式载入成 ``plugins.<目录名>`` 包;paths.DATA_DIR 指向沙箱,
    工作区与测试环境的 data/ 都不会被碰到;在线更新指向沙箱里的空目录,绝不对真实仓库跑 git fetch / pull

路径来自环境变量,仓库里不写本机路径:FRAMEWORK_ROOT 为框架根目录(含 core/);不设时按 <插件目录>/../.. 推断。
PLUGIN_DIR 可指定被测插件目录,默认就是本仓库(tests/ 的上一级)。
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.machinery
import importlib.util
import os
import shutil
import socket
import sys
import tempfile
import time
import types
from datetime import datetime

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN_DIR = os.path.abspath(os.environ.get('PLUGIN_DIR') or os.path.dirname(HERE))
PLUGIN_NAME = os.path.basename(PLUGIN_DIR)
APPID = '102000001'
OTHER_APPID = '102000009'
ROBOT_QQ = '3000000001'
OWNER = 'OWNEROPENID000000000000000000001'


def _framework_root() -> str:
    root = os.environ.get('FRAMEWORK_ROOT', '').strip()
    if not root:
        guess = os.path.dirname(os.path.dirname(PLUGIN_DIR))
        if os.path.isdir(os.path.join(guess, 'core')):
            root = guess
    if not root or not os.path.isdir(os.path.join(root, 'core')):
        raise pytest.UsageError('请设置 FRAMEWORK_ROOT=<ElainaBot 框架根目录>（需含 core/ 包）')
    return os.path.abspath(root)


FRAMEWORK_ROOT = _framework_root()
sys.dont_write_bytecode = True
if FRAMEWORK_ROOT not in sys.path:
    sys.path.insert(0, FRAMEWORK_ROOT)


# ──────── 假机器人与中央模块 ──────────────────────────────────────────────

class FakeSender:
    def __init__(self):
        self.reset()

    def reset(self):
        self.sent: list[dict] = []
        self.fail_codes: list = []          # 依次弹出:非 None 表示这一次发送失败并返回该错误码(字典则原样作为响应)
        self.records: dict[str, dict] = {}  # get_group_record 的返回值
        self.bot_states: dict[str, dict] = {}
        self.state_queries: list[str] = []
        self.error_templates = 0            # 发送失败又没有钩子接手时,框架往同一会话发的 api_error 模板
        self._n = 0

    async def _send(self, scope, target, content, kw):
        code = self.fail_codes.pop(0) if self.fail_codes else None
        call = {'scope': scope, 'target': target, 'content': content, **kw}
        self.sent.append(call)
        if code is not None:
            from core.module.hook import get_hook_manager
            data = code if isinstance(code, dict) else {'code': code, 'message': 'fake error'}
            if await get_hook_manager().pipeline('send_failed', {'appid': APPID, 'event': None, 'data': data}) is not None:
                self.error_templates += 1
            return False, data, {}
        self._n += 1
        return True, {'id': f'OFFICIAL{self._n}'}, {}

    async def send_to_group(self, group_id, content=None, **kw):
        return await self._send('group', group_id, content, kw)

    async def send_to_user(self, user_id, content=None, **kw):
        return await self._send('private', user_id, content, kw)

    async def get_group_record(self, group_id):
        return self.records.get(group_id)

    async def get_group_bot_state(self, group_id, *, return_error=False):
        self.state_queries.append(group_id)
        data = self.bot_states.get(group_id)
        if data is None:
            err = {'code': 11255, 'message': '查询失败'}
            return (None, err) if return_error else None
        return (dict(data), None) if return_error else dict(data)


class FakeBot:
    def __init__(self, appid, name):
        self.appid = appid
        self.name = name
        self.sender = FakeSender()


class FakePluginManager:
    def __init__(self):
        self.bindings = {PLUGIN_NAME: [APPID]}

    def get_plugin_bots(self):
        return {k: list(v) for k, v in self.bindings.items()}


class FakeLLM:
    """中央 LLM 的替身:responder(system_prompt, user_text, images) 返回模型文字,或抛异常。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls: list[dict] = []
        self.responder = None
        self.is_available = True

    def available(self):
        return self.is_available

    async def complete(self, messages, **kw):
        content = messages[-1]['content']
        text = next(p['text'] for p in content if p['type'] == 'text')
        images = [p['image_url']['url'] for p in content if p['type'] == 'image_url']
        self.calls.append({'system': kw.get('system_prompt', ''), 'text': text, 'images': images, 'kw': kw})
        reply = self.responder(kw.get('system_prompt', ''), text, images) if self.responder else ''
        if asyncio.iscoroutine(reply):
            reply = await reply
        return {'text': reply, 'model': 'fake-vision', 'provider_id': 'fake'}

    def config(self, public=True, section=''):
        return {'providers': [{'id': 'fake', 'name': '测试服务商', 'enabled': True, 'model': 'fake-vision',
                               'models': ['fake-vision', 'fake-text'], 'disabled_models': ['fake-text']}]}


class FakeHosting:
    def __init__(self):
        self.reset()

    def reset(self):
        self.uploads: list[dict] = []
        self.fail = False

    async def upload_any(self, image_bytes, filename='image.png', *, token_manager=None, sender=None):
        self.uploads.append({'size': len(image_bytes), 'filename': filename, 'sender': sender})
        return None if self.fail else f'https://img.example.com/{len(self.uploads)}.png'


class FakeModuleManager:
    def __init__(self):
        self.modules = {}

    def get(self, name):
        return self.modules.get(name)


class FakeApp:
    def __init__(self):
        self._bots = {}
        self.plugin_manager = FakePluginManager()
        self.module_manager = FakeModuleManager()
        from core.module.hook import HookManager
        self.hook_manager = HookManager()

    def get_bot(self, appid):
        return self._bots.get(str(appid))


# ──────── 载入插件 ──────────────────────────────────────────────────────

def _register_pkg(name, path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.machinery.ModuleSpec(name, None, is_package=True)
    spec.submodule_search_locations = [path]
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    return mod


class Env:
    pass


def _boot() -> Env:
    app = FakeApp()
    fake_app_mod = types.ModuleType('core.application')
    fake_app_mod.get_app = lambda: app
    sys.modules['core.application'] = fake_app_mod

    from core.plugin import context as ctx_mod
    ctx_mod.ctx = types.SimpleNamespace(name=PLUGIN_NAME, plugin_dir=PLUGIN_DIR)
    sandbox = tempfile.mkdtemp(prefix='pb_elainabot_test_')
    pkg = f'plugins.{PLUGIN_NAME}'
    _register_pkg('plugins', os.path.dirname(PLUGIN_DIR))
    spec = importlib.util.spec_from_file_location(pkg, os.path.join(PLUGIN_DIR, 'main.py'),
                                                  submodule_search_locations=[PLUGIN_DIR])
    main_mod = importlib.util.module_from_spec(spec)
    sys.modules[pkg] = main_mod
    paths = importlib.import_module(f'{pkg}.mod.paths')
    paths.DATA_DIR = os.path.join(sandbox, 'data')
    spec.loader.exec_module(main_mod)
    ctx_mod.ctx = None
    updater = importlib.import_module(f'{pkg}.mod.ops.updater')
    updater.REPO_DIR = os.path.join(sandbox, 'no_repo')
    os.makedirs(updater.REPO_DIR, exist_ok=True)

    env = Env()
    env.sandbox = sandbox
    env.app = app
    env.main = main_mod
    env.pkg = pkg
    env.m = lambda name: importlib.import_module(f'{pkg}.mod.{name}')
    env.bot = FakeBot(APPID, 'PB 测试机器人')
    env.other_bot = FakeBot(OTHER_APPID, '其他机器人')
    app._bots[APPID] = env.bot
    app._bots[OTHER_APPID] = env.other_bot
    env.sender = env.bot.sender
    env.llm = FakeLLM()
    env.hosting = FakeHosting()
    app.module_manager.modules = {'ai_llm': env.llm, 'image_hosting': env.hosting}
    framework = env.m('framework')
    bot_cfgs = {APPID: {'appid': APPID, 'robot_qq': ROBOT_QQ, 'owner_ids': [OWNER]},
                OTHER_APPID: {'appid': OTHER_APPID, 'robot_qq': '3000000009', 'owner_ids': []}}
    framework.bot_config = lambda appid: dict(bot_cfgs.get(str(appid)) or {})
    env.bot_cfgs = bot_cfgs
    return env


_ENV: Env | None = None


@pytest.fixture(scope='session')
def env() -> Env:
    global _ENV
    if _ENV is None:
        _ENV = _boot()
    return _ENV


def pytest_sessionfinish(session, exitstatus):
    if _ENV is not None:
        try:
            _ENV.m('store').close()
        except Exception:
            pass
        shutil.rmtree(_ENV.sandbox, ignore_errors=True)


AUDIT_PROMPT = '测试用审核口径：违规内容判为 reject。'


@pytest.fixture(autouse=True)
def clean(env):
    """每个用例前清空落盘数据与跨重载状态,恢复默认配置与假组件。"""
    store = env.m('store')
    store.close()
    shutil.rmtree(os.path.join(env.sandbox, 'data'), ignore_errors=True)
    os.makedirs(os.path.join(env.sandbox, 'data'), exist_ok=True)
    with open(os.path.join(env.sandbox, 'data', 'audit_prompt.md'), 'w', encoding='utf-8') as f:
        f.write(AUDIT_PROMPT)
    config = env.m('config')
    config._cache = None
    config._mtime = None
    state = env.m('state')
    persist = state.persistent()
    for name in list(vars(persist)):
        if not name.startswith('__') and name not in ('update_lock', 'update_check'):
            delattr(persist, name)
    env.m('framework').reset_bound_cache()
    env.m('audit.templates').load()
    env.m('outbound.longimg')._fonts = latin_fonts(env)
    env.app.plugin_manager.bindings = {PLUGIN_NAME: [APPID]}
    env.app.hook_manager.clear()
    env.sender.reset()
    env.other_bot.sender.reset()
    env.llm.reset()
    env.hosting.reset()
    yield


# ──────── 数据构造 ──────────────────────────────────────────────────────

def latin_fonts(env):
    from PIL import ImageFont
    longimg = env.m('outbound.longimg')
    return longimg.Fonts(longimg.Face(ImageFont.load_default), name='测试字体')


def free_port() -> int:
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def set_config(env, **values):
    ok, errors, _clean = env.m('config').save(values)
    assert ok, errors


def make_event(env, payload: dict, appid: str = APPID):
    from core.message.event import Event
    ev = Event.from_websocket(appid, payload)
    ev._sender = env.app.get_bot(appid).sender
    return ev


_seq = [0]


def _scene(ref: str) -> dict:
    """平台在消息里给出的引用标识。"""
    return {'message_scene': {'source': 'default', 'ext': [f'msg_idx={ref}']}} if ref else {}


def group_event(env, *, gid='GROUPOPENID0001', author='USEROPENID000001', content='', et='GROUP_MESSAGE_CREATE',
                username='玩家甲', mentions=None, attachments=None, msg_elements=None, msg_id=None, appid=APPID,
                role='member', union='', ref=''):
    _seq[0] += 1
    d = {
        'author': {'id': author, 'member_openid': author, 'bot': False, 'username': username,
                   'member_role': role, 'union_openid': union},
        'content': content, 'group_id': gid, 'group_openid': gid,
        'id': msg_id or f'ROBOT1.0_msg{_seq[0]}_{int(time.time() * 1000)}', 'message_type': 0,
        'timestamp': datetime.now().astimezone().isoformat(timespec='seconds'),
        'mentions': mentions or [],
    }
    if attachments:
        d['attachments'] = attachments
    if msg_elements:
        d['msg_elements'] = msg_elements
    d.update(_scene(ref))
    return make_event(env, {'op': 0, 's': 1, 't': et, 'id': f'{et}:{_seq[0]}', 'd': d}, appid)


def c2c_event(env, *, author='USEROPENID000001', content='', msg_id=None, appid=APPID, username='玩家甲', ref=''):
    _seq[0] += 1
    d = {
        'author': {'id': author, 'user_openid': author, 'union_openid': ''},
        'content': content, 'id': msg_id or f'ROBOT1.0_c2c{_seq[0]}_{int(time.time() * 1000)}', 'message_type': 0,
        'timestamp': datetime.now().astimezone().isoformat(timespec='seconds'),
    }
    d.update(_scene(ref))
    return make_event(env, {'op': 0, 's': 1, 't': 'C2C_MESSAGE_CREATE', 'id': f'C2C:{_seq[0]}', 'd': d}, appid)


def serve_group(env, gid='GROUPOPENID0001', group_no='123456789', name='测试群', *, full=True, proactive=True):
    """把一个群配置成提供服务:进白名单、绑定群号、全量且已授权主动消息。"""
    cfg = env.m('config').get()
    if gid not in cfg['group_whitelist']:
        set_config(env, group_whitelist=cfg['group_whitelist'] + [gid])
    ok, err = env.m('store').bind_group(APPID, gid, group_no, name=name)
    assert ok, err
    env.sender.records[gid] = {'group_id': gid, 'group_name': name, 'group_member_num': 42,
                               'is_full_access': 1 if full else 0, 'allow_proactive_msg': 1 if proactive else 0,
                               'recv_msg_setting': 'all' if full else 'at', 'bot_member_role': 'member'}


def bind_user(env, openid='USEROPENID000001', qq='10001', nickname='玩家甲'):
    ok, err = env.m('store').bind_user(APPID, openid, qq, nickname=nickname)
    assert ok, err


def tiny_png(color=(255, 0, 0), size=(8, 8)) -> bytes:
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.new('RGB', size, color).save(out, 'PNG')
    return out.getvalue()


def pass_reply(system, text, images):
    import re
    nonce = re.search(r'MSG_BEGIN_([0-9a-f]+)', system).group(1)     # 只有图片时正文里没有定界符
    return '{"nonce": "%s", "verdict": "pass", "category": ""}' % nonce


def reject_reply(category):
    def fn(system, text, images):
        return '{"nonce": "x", "verdict": "reject", "category": "%s"}' % category
    return fn
