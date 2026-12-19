"""消息入口与本插件的两条指令。

  · 消息入口用拦截器(@interceptor)而不是 handler:拦截器对每条消息(含全量群里不 @bot 的消息)都会执行,
    且不参与 handler 的匹配 —— 框架只要第一轮有 handler 匹配就不再做「补上 / 去掉开头的 /」的第二轮匹配,
    一个匹配一切的 handler 会让其他插件依赖第二轮的指令失效。拦截器只取快照、登记凭证,路由放到后台,
    返回 False 不阻断后续处理;插件机器人绑定对拦截器同样生效
  · /绑定:任何人、任何环境都只回固定提示(D1、N25),不记录填写的内容
  · /绑定群 <群号>:主框架的仅主人指令(owner_only,主人是该机器人配置的 owner_ids),把当前群绑定到群号;
    非主人触发时由主框架拒绝(@bot 时回框架的仅主人提示,全量群里不 @bot 时不回)
"""

from __future__ import annotations

import asyncio

from core.plugin.decorators import handler, interceptor

from .. import framework, prompts, store
from . import inbound

_MESSAGE_EVENTS = list(inbound.MESSAGE_EVENTS)


def _spawn(coro) -> None:
    task = asyncio.get_running_loop().create_task(coro)

    def _done(t: asyncio.Task):
        if not t.cancelled() and t.exception() is not None:
            e = t.exception()
            framework.report(f'处理消息出错：{type(e).__name__}: {e}')
    task.add_done_callback(_done)


@interceptor(priority=1000)
async def on_message(event):
    try:
        if str(getattr(event, 'event_type', '') or '') not in inbound.MESSAGE_EVENTS:
            return False
        if not framework.is_served(getattr(event, 'appid', '')) or getattr(event, 'is_bot', False):
            return False
        snap = inbound.snapshot(event)
        if not snap.msg_id or not snap.user_openid:
            return False
        inbound.register(snap)
        _spawn(inbound.route(snap))
    except Exception as e:
        framework.report(f'消息入口出错：{type(e).__name__}: {e}')
    return False


@handler(r'^/?绑定$', name='PB绑定', desc='绑定 QQ 号（暂不支持自行绑定）', priority=100, ignore_at_check=True,
         event_types=_MESSAGE_EVENTS)
async def bind_user(event, match):
    if not framework.is_served(event.appid):
        return
    snap = inbound.snapshot(event)
    scope = 'group' if snap.is_group else 'private'
    if store.user_for_event(snap.appid, snap.user_openid, snap.union_openid, scope) is None:
        store.note_unbound(snap.appid, snap.user_openid, snap.nickname, snap.group_openid if snap.is_group else '',
                           snap.union_openid)
    await inbound.reply_notice(snap, prompts.BIND_UNAVAILABLE)


@handler(r'^/?绑定群(?:\s+(?P<no>\S+))?\s*$', name='PB绑定群', desc='仅主人：把当前群绑定到群号', priority=100,
         owner_only=True, group_only=True, ignore_at_check=True,
         event_types=['GROUP_AT_MESSAGE_CREATE', 'GROUP_MESSAGE_CREATE'])
async def bind_group(event, match):
    if not framework.is_served(event.appid):
        return
    snap = inbound.snapshot(event)
    no = (match.group('no') if match else '') or ''
    if not store.QQ_RE.match(no):
        await inbound.reply_notice(snap, prompts.GROUP_BIND_BAD)
        return
    ok, err = store.bind_group(snap.appid, snap.group_openid, no)
    if not ok:
        await inbound.reply_notice(snap, prompts.GROUP_BIND_CONFLICT if '其他群' in err else prompts.GROUP_BIND_FAILED)
        return
    framework.log.info(f'[绑定] 主人把群 {snap.group_openid} 绑定到群号 {no}')
    try:
        from . import admission
        await admission.group_state(snap.appid, snap.group_openid)
    except Exception:
        pass
    await inbound.reply_notice(snap, prompts.GROUP_BIND_OK)

