"""启停编排:载入配置与模板白名单 → 注册面板与发送失败的钩子 → 启动 OneBot 端点 → 后台任务(配置轮询、检查更新)。

热重载时框架先调 on_unload(``stop``)再载入新代码(``start``):面板页注销、端点先关后开、后台任务取消、
数据库连接关闭,新旧代码不会同时生效。Overflow 断线后会自动重连(不重走启动序列)。
"""

from __future__ import annotations

import asyncio

from . import config, framework, store
from .audit import reviewer as audit
from .audit import templates
from .onebot import server as onebot
from .ops import updater
from .webui import main as webui

_CONFIG_POLL = 3.0
_UPDATE_CHECK_DELAY = 10.0
_tasks: list[asyncio.Task] = []


async def _config_loop() -> None:
    while True:
        await asyncio.sleep(_CONFIG_POLL)
        try:
            changed = config.check_reload()
            if changed:
                framework.log.info('检测到 config.yaml 变更，已重新载入')
                await apply_config(*changed)
        except Exception as e:
            framework.log.warning(f'重新载入配置失败: {e}')


async def _update_check_later() -> None:
    """加载后在后台检查一次远程更新,只提示不动手;距上次检查不足半小时就不联网。"""
    await asyncio.sleep(_UPDATE_CHECK_DELAY)
    try:
        await asyncio.to_thread(updater.startup_check)
    except Exception as e:
        framework.log.debug(f'后台检查更新失败: {e}')


async def apply_config(old: dict, new: dict) -> None:
    if any(old.get(k) != new.get(k) for k in ('onebot_port', 'onebot_token')):
        await onebot.start()
    if old.get('pb_prefix') != new.get('pb_prefix'):
        templates.load()
    if any(old.get(k) != new.get(k) for k in ('audit_provider_id', 'audit_model')):
        audit.clear_cache()
    if old.get('dry_run') != new.get('dry_run'):
        framework.log.warning(f'[配置] 预演模式已{"开启" if new.get("dry_run") else "关闭，审核通过的消息将真实发送"}')


async def start() -> None:
    cfg = config.load()
    templates.load()
    webui.register()
    framework.handle_send_failures()
    await onebot.start()
    loop = asyncio.get_running_loop()
    _tasks.append(loop.create_task(_config_loop()))
    _tasks.append(loop.create_task(_update_check_later()))
    served = framework.served_appids()
    framework.log.info(f'PB 桥接已加载：{"预演模式" if cfg["dry_run"] else "真实发送"}，'
                       f'服务机器人 {len(served)} 个，白名单群 {len(cfg["group_whitelist"])} 个'
                       + ('' if served else '（本插件还没有绑定机器人，不处理任何消息）'))
    if not audit.load_prompt():
        framework.log.warning('[审核] 缺少审核口径（mod/audit/audit_prompt.md），PB 的输出将全部拦截')


async def stop() -> None:
    for task in _tasks:
        task.cancel()
    _tasks.clear()
    webui.unregister()
    await onebot.stop()
    store.close()
