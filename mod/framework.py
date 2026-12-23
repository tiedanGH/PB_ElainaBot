"""主框架访问门面。

本插件对 ``core.*`` 的运行期依赖集中在这里:取 Application / 机器人与 sender、插件机器人绑定、机器人配置
(robot_qq、owner_ids)、中央模块(ai_llm、image_hosting)、发送失败的钩子、日志与错误上报。其余模块只 import 本模块,
单测替换 core.application 即可脱离真实框架运行。

中央模块与机器人对象都每次现取、不缓存:它们热重载后会换成新实例。
"""

from __future__ import annotations

import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar

from core.base.logger import PLUGIN, get_logger, report_error_raw

from . import state

log = get_logger(PLUGIN, 'PB桥接')

_BOUND_TTL = 5.0
_bound_cache: tuple[float, frozenset] = (0.0, frozenset())


def app():
    try:
        from core.application import get_app
        return get_app()
    except Exception:
        return None


def get_bot(appid):
    a = app()
    if a is None or not appid:
        return None
    try:
        return a.get_bot(str(appid))
    except Exception:
        return None


def sender(appid):
    bot = get_bot(appid)
    return getattr(bot, 'sender', None) if bot is not None else None


def served_appids() -> frozenset:
    """本插件服务的机器人 = 插件机器人绑定里绑定给本插件的机器人。

    没有绑定任何机器人时不服务任何机器人(框架此时会把所有机器人的消息都交给本插件,
    而 PB 只能跑在专用机器人上),面板会提示先去绑定。短 TTL 缓存避免每条消息都复制绑定表。
    """
    global _bound_cache
    now = time.monotonic()
    if now < _bound_cache[0]:
        return _bound_cache[1]
    result = frozenset()
    a = app()
    pm = getattr(a, 'plugin_manager', None) if a is not None else None
    if pm is not None:
        try:
            bound = (pm.get_plugin_bots() or {}).get(state.PLUGIN_NAME)
            result = frozenset(str(b) for b in bound) if bound else frozenset()
        except Exception:
            result = frozenset()
    _bound_cache = (now + _BOUND_TTL, result)
    return result


def reset_bound_cache() -> None:
    global _bound_cache
    _bound_cache = (0.0, frozenset())


def is_served(appid) -> bool:
    return bool(appid) and str(appid) in served_appids()


def bot_config(appid) -> dict:
    try:
        from core.base.config import cfg
        data = cfg.get_bot_config(str(appid))
        return dict(data) if isinstance(data, dict) else {}
    except Exception:
        return {}


def robot_qq(appid) -> str:
    """机器人自己的 QQ 号(交给 PB 当 self_id);没有配置时返回空串,端点拒绝该机器人的连接。"""
    value = str(bot_config(appid).get('robot_qq') or '').strip()
    return value if value.isdigit() else ''


def bot_name(appid) -> str:
    bot = get_bot(appid)
    name = getattr(bot, 'name', '') if bot is not None else ''
    return str(name or bot_config(appid).get('name') or appid)


def plugin_version() -> str:
    """已加载的入口模块里的版本号。"""
    mod = sys.modules.get(f'plugins.{state.PLUGIN_NAME}')
    meta = getattr(mod, '__plugin_meta__', None) if mod is not None else None
    return str((meta or {}).get('version') or '')


def module(name: str):
    """中央模块(ai_llm、image_hosting):每次现取,未加载返回 None。"""
    a = app()
    mm = getattr(a, 'module_manager', None) if a is not None else None
    if mm is None:
        return None
    try:
        return mm.get(name)
    except Exception:
        return None


_own_failures: ContextVar[bool] = ContextVar('pb_own_failures', default=False)


@contextmanager
def own_failures():
    """其间的发送失败由本插件自己处理(换凭证、去掉附加内容重发、记进出站记录),框架不再往同一会话发 api_error 模板。"""
    token = _own_failures.set(True)
    try:
        yield
    finally:
        _own_failures.reset(token)


async def _on_send_failed(data):
    return None if _own_failures.get() else data        # None 表示已经处理,其他插件的发送原样放行


def handle_send_failures() -> None:
    """注册 send_failed 钩子,插件卸载时由框架注销。返回 None 会中断后面的回调,所以排到最后。"""
    from core.module.hook import get_hook_manager
    get_hook_manager().register('send_failed', _on_send_failed, owner=state.PLUGIN_NAME, priority=10000)


def report(content: str, *, appid: str = '', context=None, tb: str = '') -> None:
    """写进框架的报错记录(面板「报错日志」可见)。"""
    try:
        report_error_raw(PLUGIN, 'PB桥接', content=content, tb=tb, context=context or '', appid=appid)
    except Exception:
        pass
    log.warning(content)
