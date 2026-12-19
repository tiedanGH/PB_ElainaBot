"""服务准入(§4.1):PB 功能只在同时满足以下条件的群里提供 ——
在群白名单里(按 group_openid)、已绑定群号、是全量群、群主已授权主动消息。私聊要求用户已绑定。

全量与主动授权读框架 data.db 里的群记录(sender.get_group_record,不调平台接口);记录缺字段时调
get_group_bot_state 刷新(平台接口,每群限频)。收到 GROUP_MESSAGE_CREATE 本身就证明是全量群。
"""

from __future__ import annotations

import time

from .. import config, framework, prompts, state, store

_REFRESH_INTERVAL = 60.0


def whitelisted(group_openid: str) -> bool:
    return bool(group_openid) and group_openid in config.get()['group_whitelist']


def _flag(value):
    if value is None or value == '':
        return None
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return bool(value)


async def group_state(appid: str, group_openid: str, *, refresh: bool = True) -> dict:
    """{'full': bool|None, 'proactive': bool|None, 'name': str};None 表示未知。"""
    sender = framework.sender(appid)
    result = {'full': None, 'proactive': None, 'name': ''}
    if sender is None:
        return result
    rec = None
    try:
        rec = await sender.get_group_record(group_openid)
    except Exception as e:
        framework.log.debug(f'读取群记录失败：{e}')
    if isinstance(rec, dict):
        result['name'] = str(rec.get('group_name') or '')
        if rec.get('recv_msg_setting'):
            result['full'] = rec.get('recv_msg_setting') == 'all'
        elif rec.get('is_full_access') is not None:
            result['full'] = _flag(rec.get('is_full_access'))
        result['proactive'] = _flag(rec.get('allow_proactive_msg'))
    need = result['full'] is None or result['proactive'] is None or not result['full'] or not result['proactive']
    if refresh and need:
        last = state.slot('group_state_refresh', dict)
        now = time.monotonic()
        if now - last.get((appid, group_openid), -1e9) >= _REFRESH_INTERVAL:
            last[(appid, group_openid)] = now
            try:
                data, _err = await sender.get_group_bot_state(group_openid, return_error=True)
            except Exception as e:
                data = None
                framework.log.debug(f'刷新群状态失败：{e}')
            if isinstance(data, dict):
                if data.get('recv_msg_setting'):
                    result['full'] = data.get('recv_msg_setting') == 'all'
                if data.get('allow_proactive_msg') is not None:
                    result['proactive'] = _flag(data.get('allow_proactive_msg'))
    if result['name']:
        store.set_group_name(appid, group_openid, result['name'])
    return result


async def check_group(appid: str, group_openid: str, *, event_type: str = '') -> tuple[bool, str]:
    """返回 (是否提供服务, 拒绝时的固定提示)。非白名单群统一回同一条,不说明其他条件(§0.1 第 5a 条)。"""
    if not whitelisted(group_openid):
        return False, prompts.REFUSE_NOT_WHITELISTED
    if store.group_by_openid(appid, group_openid) is None:
        return False, prompts.REFUSE_GROUP_UNBOUND
    st = await group_state(appid, group_openid)
    if event_type == 'GROUP_MESSAGE_CREATE':
        st['full'] = True
    if st['full'] is False:
        return False, prompts.REFUSE_NOT_FULL
    if st['proactive'] is False:
        return False, prompts.REFUSE_NO_PROACTIVE
    if st['full'] is None or st['proactive'] is None:
        return False, prompts.REFUSE_STATE_UNKNOWN
    return True, ''


async def group_enabled(appid: str, group_openid: str) -> tuple[bool, str]:
    """PB 主动发往某群前的检查(决策 16):条件与群聊准入相同。"""
    ok, notice = await check_group(appid, group_openid)
    return ok, notice
