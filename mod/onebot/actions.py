"""OneBot v11 action 处理(Overflow → 本插件),字段按 Overflow 实际解析的类型给出。

  · 查询类(Q1–Q9):PB 只能看到已绑定的真实 QQ 号与群号(红线 5);群成员列表只含记录过且已绑定的成员,外加 bot 自己
    (Overflow 每次发群消息前都看 bot 自己的禁言时间,成员表里没有 bot 就会每次都来查)
  · 发消息类:先分配整数 message_id 立即应答(Overflow 同一时间只允许一个请求在途、10 秒超时),
    转换、审核与发送放到后台按目标串行处理;目标群未启用服务、目标 QQ 未绑定时直接应答失败
  · 合并转发也按发消息处理,后台转成长图再发(outbound/forward.py)
  · 应答里的 echo 原样带回(Overflow 的 echo 从 0 开始计数,不能按真假判断);数字字段一律给数字,布尔字段给真布尔,
    类型不对会让 Overflow 的启动序列失败并关掉 Mirai Console
"""

from __future__ import annotations

import asyncio
import time

from .. import framework, state, store
from ..outbound import pipeline as outbound
from . import msgcache

APP_NAME = 'pb-onebot'
_RESOLVE_TIMEOUT = 6.0
_KEEP_IMAGE_BYTES = 2 * 1024 * 1024
_TRIGGER_TTL = 600.0


def ok(data=None) -> dict:
    return {'status': 'ok', 'retcode': 0, 'data': data, 'message': '', 'wording': ''}


def failed(code: int, message: str) -> dict:
    return {'status': 'failed', 'retcode': code, 'data': None, 'message': message, 'wording': message}


async def respond(conn, data: dict) -> None:
    action = str(data.get('action') or '')
    params = data.get('params') if isinstance(data.get('params'), dict) else {}
    handler = HANDLERS.get(action)
    try:
        result = await handler(conn, params) if handler else failed(1404, f'不支持的 action：{action}')
    except Exception as e:
        framework.log.warning(f'[OneBot] 处理 {action} 出错：{type(e).__name__}: {e}')
        result = failed(1500, f'处理 {action} 出错')
    if 'echo' in data:
        result = dict(result)
        result['echo'] = data['echo']
    await conn.send(result)


def _int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# ──────── 查询类 ────────────────────────────────────────────────────────

async def get_version_info(conn, params):
    conn.sequence_started()
    return ok({'app_name': APP_NAME, 'app_version': framework.plugin_version() or '0', 'protocol_version': 'v11'})


async def get_login_info(conn, params):
    return ok({'user_id': conn.self_id, 'nickname': framework.bot_name(conn.appid)})


async def get_status(conn, params):
    return ok({'online': True, 'good': True})


async def get_friend_list(conn, params):
    return ok([{'user_id': _int(u['qq']), 'nickname': u.get('nickname') or str(u['qq']), 'remark': ''}
               for u in store.users(conn.appid, limit=100000)])


async def _record(conn, group_openid: str) -> dict:
    sender = framework.sender(conn.appid)
    if sender is None:
        return {}
    try:
        rec = await sender.get_group_record(group_openid)
    except Exception:
        rec = None
    return rec if isinstance(rec, dict) else {}


async def _group_info(conn, g: dict) -> dict:
    rec = await _record(conn, g['group_openid'])
    name = g.get('group_name') or str(rec.get('group_name') or '') or str(g['group_no'])
    return {'group_id': _int(g['group_no']), 'group_name': name,
            'member_count': _int(rec.get('group_member_num')), 'max_member_count': 0}


async def get_group_list(conn, params):
    groups = store.groups(conn.appid)
    infos = [await _group_info(conn, g) for g in groups]
    conn.sequence_groups([i['group_id'] for i in infos])
    return ok(infos)


async def get_group_info(conn, params):
    g = store.group_by_no(conn.appid, _int(params.get('group_id')))
    if g is None:
        return failed(1404, '群号未绑定')
    return ok(await _group_info(conn, g))


def _member(group_no: int, user_id: int, nickname: str, role: str = 'member', last: float = 0) -> dict:
    role = role if role in ('owner', 'admin', 'member') else 'member'
    return {'group_id': group_no, 'user_id': user_id, 'nickname': nickname, 'card': nickname, 'sex': 'unknown',
            'age': 0, 'area': '', 'join_time': 0, 'last_sent_time': int(last or 0), 'level': '0', 'qq_level': 0,
            'role': role, 'unfriendly': False, 'title': '', 'title_expire_time': 0, 'card_changeable': False,
            'shut_up_timestamp': 0}


async def _bot_member(conn, g: dict) -> dict:
    rec = await _record(conn, g['group_openid'])
    return _member(_int(g['group_no']), conn.self_id, framework.bot_name(conn.appid),
                   str(rec.get('bot_member_role') or 'member'))


async def get_group_member_list(conn, params):
    group_no = _int(params.get('group_id'))
    try:
        g = store.group_by_no(conn.appid, group_no)
        if g is None:
            return failed(1404, '群号未绑定')
        members = [_member(group_no, _int(m['qq']), m.get('nickname') or str(m['qq']), m.get('role') or 'member', m.get('last'))
                   for m in store.bound_members(conn.appid, g['group_openid'])]
        members.append(await _bot_member(conn, g))
        return ok(members)
    finally:
        conn.member_list_sent(group_no)


async def get_group_member_info(conn, params):
    group_no, user_id = _int(params.get('group_id')), _int(params.get('user_id'))
    g = store.group_by_no(conn.appid, group_no)
    if g is None:
        return failed(1404, '群号未绑定')
    if user_id == conn.self_id:
        return ok(await _bot_member(conn, g))
    u = store.user_by_qq(conn.appid, user_id)
    if u is None:
        return failed(1404, '该成员未绑定')
    m = store.member(conn.appid, g['group_openid'], store.member_openid_of(u)) or {}
    return ok(_member(group_no, user_id, m.get('nickname') or u.get('nickname') or str(user_id),
                      m.get('role') or 'member', m.get('last')))


async def get_stranger_info(conn, params):
    user_id = _int(params.get('user_id'))
    if user_id == conn.self_id:
        return ok({'user_id': user_id, 'nickname': framework.bot_name(conn.appid), 'sex': 'unknown', 'age': 0})
    u = store.user_by_qq(conn.appid, user_id)
    if u is None:
        return failed(1404, '该用户未绑定')
    return ok({'user_id': user_id, 'nickname': u.get('nickname') or str(user_id), 'sex': 'unknown', 'age': 0})


async def get_msg(conn, params):
    rec = msgcache.get(params.get('message_id'))
    if rec is None or rec.get('_appid') not in ('', conn.appid):
        return failed(1404, '消息不存在或已过期')
    return ok(msgcache.public(rec))


async def unsupported(conn, params):
    return failed(1404, '官方机器人不支持该操作')


# ──────── 发消息类 ──────────────────────────────────────────────────────

def _slim(message) -> list:
    """缓存给 get_msg 用的消息段:过大的 base64 图片换成占位,避免缓存吃内存。"""
    out = []
    for seg in message if isinstance(message, list) else [{'type': 'text', 'data': {'text': str(message or '')}}]:
        if not isinstance(seg, dict):
            continue
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if seg.get('type') == 'image' and len(str(data.get('file') or '')) > _KEEP_IMAGE_BYTES:
            seg = {'type': 'image', 'data': {'file': 'image', 'url': ''}}
        out.append(seg)
    return out


def note_trigger(target_key: str, info: dict) -> None:
    """记下某个目标最近一次触发 PB 的用户与指令(拦截留档时写「触发者」用)。"""
    state.slot('last_trigger', dict)[target_key] = dict(info, ts=time.time())


def _trigger(target_key: str) -> dict:
    info = state.slot('last_trigger', dict).get(target_key) or {}
    return info if time.time() - info.get('ts', 0) <= _TRIGGER_TTL else {}


def _remember(conn, target, message) -> int:
    """登记 PB 发出的一条消息,供之后的 get_msg 取回;返回分配的整数 ID。"""
    rec = {'message_type': target.scope, 'sub_type': 'normal' if target.scope == 'group' else 'friend',
           'user_id': conn.self_id, 'message': _slim(message), 'raw_message': '',
           'sender': {'user_id': conn.self_id, 'nickname': framework.bot_name(conn.appid)}}
    if target.scope == 'group':
        rec['group_id'] = _int(target.number)
    return msgcache.put(rec, appid=conn.appid)


async def _accept_send(conn, target, message) -> dict:
    mid = _remember(conn, target, message)
    conn.spawn(outbound.process(target, message, int_id=mid, ctx=_trigger(target.key)))
    return ok({'message_id': mid})


async def _group_target(conn, group_id):
    try:
        return await asyncio.wait_for(outbound.resolve_group(conn.appid, _int(group_id)), _RESOLVE_TIMEOUT)
    except asyncio.TimeoutError:
        return None, '查询群状态超时'


async def send_group_msg(conn, params):
    target, reason = await _group_target(conn, params.get('group_id'))
    if target is None:
        return failed(1403, f'不能发往该群：{reason}')
    return await _accept_send(conn, target, params.get('message'))


async def send_private_msg(conn, params):
    target, reason = outbound.resolve_user(conn.appid, _int(params.get('user_id')))
    if target is None:
        return failed(1403, f'不能发给该用户：{reason}')
    return await _accept_send(conn, target, params.get('message'))


async def send_msg(conn, params):
    kind = str(params.get('message_type') or '')
    if kind == 'group' or (not kind and params.get('group_id')):
        return await send_group_msg(conn, params)
    return await send_private_msg(conn, params)


async def _accept_forward(conn, target, reason, params) -> dict:
    if target is None:
        return failed(1403, f'不能发往该目标：{reason}')
    if not isinstance(params.get('messages'), list) or not params['messages']:
        return failed(1400, '转发消息没有内容')
    mid = _remember(conn, target, '[转发消息]')
    conn.spawn(outbound.process_forward(target, params, int_id=mid, ctx=_trigger(target.key)))
    return ok({'message_id': mid})


async def send_group_forward_msg(conn, params):
    target, reason = await _group_target(conn, params.get('group_id'))
    return await _accept_forward(conn, target, reason, params)


async def send_private_forward_msg(conn, params):
    target, reason = outbound.resolve_user(conn.appid, _int(params.get('user_id')))
    return await _accept_forward(conn, target, reason, params)


async def can_send_image(conn, params):
    return ok({'yes': True})


async def can_send_record(conn, params):
    return ok({'yes': False})


HANDLERS = {
    'get_version_info': get_version_info,
    'get_login_info': get_login_info,
    'get_status': get_status,
    'get_friend_list': get_friend_list,
    'get_group_list': get_group_list,
    'get_group_info': get_group_info,
    'get_group_member_list': get_group_member_list,
    'get_group_member_info': get_group_member_info,
    'get_stranger_info': get_stranger_info,
    'get_msg': get_msg,
    'delete_msg': unsupported,
    'get_credentials': unsupported,
    'get_cookies': unsupported,
    'get_csrf_token': unsupported,
    'send_group_msg': send_group_msg,
    'send_private_msg': send_private_msg,
    'send_msg': send_msg,
    'send_group_forward_msg': send_group_forward_msg,
    'send_private_forward_msg': send_private_forward_msg,
    'can_send_image': can_send_image,
    'can_send_record': can_send_record,
}
