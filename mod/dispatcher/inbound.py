"""消息入口:官方机器人收到的每条消息先登记被动凭证,再按准入与路由规则决定是否转给 PB。

  · 服务群与私聊里的每条消息都登记进被动消息池(§5.2),记录群成员与昵称
  · 只有「/ + PB 指令名」才转给 PB(开头的 / 改成 PB 端前缀,D18);其余消息不转发
  · 群里发 PB 指令或 @bot 但不满足准入条件时回固定提示(§0.1 第 5a 条);/ 后面不是 PB 指令名的不回
  · 触发者必须已绑定 QQ 号,没有绑定时回提示与绑定按钮;PB 只看到绑定的真实 QQ 号与群号(红线 5)

框架在 handler 链结束后会清空 event.raw,所以这里先把需要的字段一次取完。
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field

from .. import config, framework, prompts, store
from ..onebot import actions, msgcache
from ..onebot import server as onebot
from ..outbound import pipeline as outbound
from ..outbound import pool
from . import admission, binding, router

MESSAGE_EVENTS = ('GROUP_AT_MESSAGE_CREATE', 'GROUP_MESSAGE_CREATE', 'C2C_MESSAGE_CREATE')
_MENTION_TOKEN_RE = re.compile(r'<@!?([^>\s]+)>')


@dataclass
class Snapshot:
    appid: str
    event_type: str
    msg_id: str
    group_openid: str
    user_openid: str
    union_openid: str
    nickname: str
    role: str
    raw_content: str
    mentions: list = field(default_factory=list)
    attachments: list = field(default_factory=list)
    msg_elements: list = field(default_factory=list)
    is_at_self: bool = False
    ts: float = 0.0
    ref: str = ''               # 引用这条消息时要用的标识(REFIDX)

    @property
    def is_group(self) -> bool:
        return self.event_type.startswith('GROUP_')

    @property
    def chat(self) -> str:
        return pool.group_key(self.group_openid) if self.is_group else pool.user_key(self.user_openid)


def snapshot(event) -> Snapshot:
    raw_user = str(getattr(event, 'raw_user_id', '') or event.user_id or '')
    user_id = str(event.user_id or '')
    union = user_id if user_id and user_id != raw_user else str(getattr(event, 'union_openid', '') or '')
    if union == raw_user:
        union = ''
    return Snapshot(
        appid=str(event.appid or ''), event_type=str(event.event_type or ''),
        msg_id=str(getattr(event, 'message_id', '') or ''), group_openid=str(event.group_id or ''),
        user_openid=raw_user, union_openid=union,
        nickname=str(getattr(event, 'member_nickname', '') or getattr(event, 'username', '') or ''),
        role=str(getattr(event, 'member_role', '') or ''),
        raw_content=str(getattr(event, 'raw_content', '') or getattr(event, 'content', '') or ''),
        mentions=[dict(m) for m in (getattr(event, 'mentions', None) or []) if isinstance(m, dict)],
        attachments=[dict(a) for a in (getattr(event, 'attachments', None) or []) if isinstance(a, dict)],
        msg_elements=[dict(e) for e in (getattr(event, 'msg_elements', None) or []) if isinstance(e, dict)],
        is_at_self=bool(getattr(event, 'is_at_self', False)), ts=time.time(),
        ref=str(getattr(event, 'message_reference_id', '') or ''))


def _mention_id(m: dict) -> str:
    return str(m.get('member_openid') or m.get('id') or '')


def _norm_url(url: str) -> str:
    url = html.unescape(str(url or '').strip())
    if url.startswith('//'):
        return 'https:' + url
    if url and not re.match(r'^[a-z]+://', url, re.IGNORECASE):
        return 'https://' + url
    return url


def _image_segments(attachments) -> list[dict]:
    segs = []
    for a in attachments or []:
        if str(a.get('content_type') or '').startswith('image/') and a.get('url'):
            url = _norm_url(a['url'])
            segs.append({'type': 'image', 'data': {'file': url, 'url': url}})
    return segs


def build_segments(snap: Snapshot, text: str, prefix_rewritten: bool) -> list[dict]:
    """指令文字(已去掉开头的 @bot、已改写前缀)→ OneBot 消息段:@ 他人转成 at 段(已绑定的用 QQ 号)。"""
    segs: list[dict] = []
    by_id = {_mention_id(m): m for m in snap.mentions}
    pos = 0
    for m in _MENTION_TOKEN_RE.finditer(text):
        if m.start() > pos:
            segs.append({'type': 'text', 'data': {'text': text[pos:m.start()]}})
        oid = m.group(1)
        mention = by_id.get(oid, {})
        binding = store.user_by_openid(snap.appid, oid)
        if binding:
            segs.append({'type': 'at', 'data': {'qq': str(binding['qq'])}})
        else:
            name = str(mention.get('username') or mention.get('nickname') or store.nickname_of(snap.appid, oid) or '')
            segs.append({'type': 'text', 'data': {'text': f'@{name}' if name else ''}})
        pos = m.end()
    if pos < len(text):
        segs.append({'type': 'text', 'data': {'text': text[pos:]}})
    segs = [s for s in segs if s['type'] != 'text' or s['data']['text']]
    segs += _image_segments(snap.attachments)
    return segs


def _raw_message(segs: list[dict]) -> str:
    out = []
    for s in segs:
        if s['type'] == 'text':
            out.append(s['data']['text'])
        elif s['type'] == 'at':
            out.append(f'[CQ:at,qq={s["data"]["qq"]}]')
        elif s['type'] == 'image':
            out.append('[CQ:image,file=image]')
        elif s['type'] == 'reply':
            out.append(f'[CQ:reply,id={s["data"]["id"]}]')
    return ''.join(out)


def _quoted_record(snap: Snapshot, self_id: int, group_no: str) -> int | None:
    """被引用的消息(R4):用事件里的 msg_elements 组装,分配整数 ID 供 get_msg 返回(PB 要取其中的图片)。"""
    for el in snap.msg_elements:
        segs = []
        content = str(el.get('content') or '')
        content = _MENTION_TOKEN_RE.sub('', content).strip()
        if content:
            segs.append({'type': 'text', 'data': {'text': content}})
        segs += _image_segments(el.get('attachments') or [])
        if not segs:
            continue
        author = el.get('author') if isinstance(el.get('author'), dict) else {}
        oid = str(author.get('member_openid') or author.get('user_openid') or author.get('id') or '')
        binding = store.user_by_openid(snap.appid, oid) if oid else None
        user_id = int(binding['qq']) if binding else (self_id if author.get('bot') else 0)
        rec = {'message_type': 'group' if snap.is_group else 'private', 'sub_type': 'normal' if snap.is_group else 'friend',
               'user_id': user_id, 'message': segs, 'raw_message': _raw_message(segs),
               'sender': {'user_id': user_id, 'nickname': str(author.get('username') or '')}}
        if snap.is_group and group_no:
            rec['group_id'] = int(group_no)
        return msgcache.put(rec, appid=snap.appid)
    return None


def build_event(snap: Snapshot, user: dict, group: dict | None, text: str) -> dict:
    """转给 Overflow 的 OneBot v11 message 事件。"""
    self_id = onebot.self_id(snap.appid)
    segs = build_segments(snap, text, True)
    group_no = str(group['group_no']) if group else ''
    quoted = _quoted_record(snap, self_id, group_no)
    if quoted is not None:
        segs.insert(0, {'type': 'reply', 'data': {'id': str(quoted)}})
    qq = int(user['qq'])
    nickname = snap.nickname or user.get('nickname') or str(qq)
    if snap.is_group:
        sender = {'user_id': qq, 'nickname': nickname, 'card': nickname, 'sex': 'unknown', 'age': 0,
                  'area': '', 'level': '', 'role': 'owner' if snap.role == 'owner' else ('admin' if snap.role == 'admin' else 'member'),
                  'title': ''}
    else:
        sender = {'user_id': qq, 'nickname': nickname, 'sex': 'unknown', 'age': 0}
    record = {'message_type': 'group' if snap.is_group else 'private',
              'sub_type': 'normal' if snap.is_group else 'friend',
              'user_id': qq, 'message': segs, 'raw_message': _raw_message(segs), 'font': 0, 'sender': sender,
              'time': int(snap.ts)}
    if snap.is_group:
        record['group_id'] = int(group_no)
    mid = msgcache.put(record, official_id=snap.msg_id, appid=snap.appid, chat=snap.chat, ref=snap.ref)
    event = dict(record)
    event.update({'post_type': 'message', 'self_id': self_id, 'message_id': mid})
    return event


def _reply_target(snap: Snapshot) -> outbound.Target:
    if snap.is_group:
        g = store.group_by_openid(snap.appid, snap.group_openid) or {}
        return outbound.Target(snap.appid, 'group', snap.group_openid, str(g.get('group_no') or ''),
                               g.get('group_name') or str(g.get('group_no') or snap.group_openid[:8]))
    u = store.user_by_openid(snap.appid, snap.user_openid) or {}
    return outbound.Target(snap.appid, 'private', snap.user_openid, str(u.get('qq') or ''),
                           u.get('nickname') or snap.nickname or snap.user_openid[:8])


async def reply_notice(snap: Snapshot, text: str, buttons: list | None = None) -> None:
    """回一条固定提示,引用触发它的那条消息。"""
    quote = outbound.Quote(snap.ref, snap.msg_id) if snap.ref else None
    await outbound.send_notice(_reply_target(snap), text, buttons=buttons, quote=quote)


def register(snap: Snapshot) -> None:
    """每条消息都登记被动凭证,并记录群成员与昵称。"""
    pool.register(snap.chat, snap.msg_id, snap.appid)
    if snap.is_group:
        store.note_member(snap.appid, snap.group_openid, snap.user_openid, snap.nickname, snap.role, snap.union_openid)
    store.user_for_event(snap.appid, snap.user_openid, snap.union_openid, 'group' if snap.is_group else 'private')
    store.touch_user(snap.appid, snap.user_openid, snap.nickname)


async def handle(event) -> None:
    """同步走完一条消息(登记 + 路由);拦截器里路由放后台,这里供直接调用。"""
    if str(getattr(event, 'event_type', '') or '') not in MESSAGE_EVENTS:
        return
    if not framework.is_served(getattr(event, 'appid', '')) or getattr(event, 'is_bot', False):
        return
    snap = snapshot(event)
    if not snap.msg_id or not snap.user_openid:
        return
    register(snap)
    await route(snap)


def command_text(snap: Snapshot) -> tuple[str, bool]:
    """去掉开头的 @bot 后的正文,以及是否去掉过 @bot。"""
    other_ids = {_mention_id(m) for m in snap.mentions if not m.get('is_you')}
    return router.strip_leading_mentions(snap.raw_content, other_ids)


async def route(snap: Snapshot) -> None:
    text, stripped = command_text(snap)
    if router.is_own_command(text):
        return
    cmd = router.match_command(text)
    if snap.is_group:
        at_bot = snap.is_at_self or stripped or snap.event_type == 'GROUP_AT_MESSAGE_CREATE'
        if not cmd and not at_bot:
            return
        ok, notice = await admission.check_group(snap.appid, snap.group_openid, event_type=snap.event_type)
        if not ok:
            await reply_notice(snap, notice)
            return
        if not cmd:
            return
    elif not cmd:
        return
    user = store.user_for_event(snap.appid, snap.user_openid, snap.union_openid, 'group' if snap.is_group else 'private')
    if user is None:
        store.note_unbound(snap.appid, snap.user_openid, snap.nickname, snap.group_openid if snap.is_group else '',
                           snap.union_openid)
        await reply_notice(snap, *binding.need_bind())
        return
    if not onebot.connected(snap.appid):
        await reply_notice(snap, prompts.PB_OFFLINE)
        return
    group = store.group_by_openid(snap.appid, snap.group_openid) if snap.is_group else None
    forwarded = router.rewrite_prefix(text, config.get()['pb_prefix'])
    event = build_event(snap, user, group, forwarded)
    actions.note_trigger(_reply_target(snap).key, {'user_openid': snap.user_openid, 'user_qq': str(user['qq']),
                                                   'command': forwarded[:200]})
    if not await onebot.push_event(snap.appid, event):
        await reply_notice(snap, prompts.PB_OFFLINE)
