"""整数消息 ID 与近期消息缓存(I1、Q9)。

Overflow 要求 message_id 是 32 位整数(mirai 的 MsgId.messageId 为 Int),官方的消息 ID 是字符串;收发两个方向都分配
31 位正整数并双向缓存。缓存同时保存消息内容,供 get_msg 返回(引用回复、被引用消息里的图片都靠它);收到的消息还记下
所在会话与平台给的引用标识,PB 引用它时据此转成官方的引用。
放在 state.persistent() 上,热重载后 PB 引用旧消息仍能取到。
"""

from __future__ import annotations

import random
import time
from collections import OrderedDict

from .. import state

CAPACITY = 3000
_MASK = 0x7FFFFFFF


class _Cache:
    def __init__(self):
        self.next_id = random.randint(1, 1 << 30)
        self.items: OrderedDict[int, dict] = OrderedDict()
        self.official: dict[tuple[str, str], int] = {}

    def new_id(self) -> int:
        while True:
            mid = self.next_id & _MASK
            self.next_id = (self.next_id + 1) & _MASK
            if mid and mid not in self.items:
                return mid


def _cache() -> _Cache:
    return state.slot('msgcache', _Cache)


def put(record: dict, *, official_id: str = '', appid: str = '', chat: str = '', ref: str = '') -> int:
    """登记一条消息并返回分配的整数 ID。record 是 get_msg 要返回的字段(不含 message_id);
    chat 是会话(与发送目标的 key 相同),ref 是官方引用这条消息时要用的标识(REFIDX,与消息 ID 不同)。"""
    c = _cache()
    mid = c.new_id()
    rec = dict(record)
    rec.setdefault('time', int(time.time()))
    rec['message_id'] = mid
    rec['real_id'] = mid
    rec['_appid'] = str(appid or '')
    rec['_official'] = official_id or ''
    rec['_chat'], rec['_ref'] = chat, ref
    c.items[mid] = rec
    if official_id:
        c.official[(str(appid or ''), official_id)] = mid
    while len(c.items) > CAPACITY:
        old_id, old = c.items.popitem(last=False)
        c.official.pop((old.get('_appid', ''), old.get('_official', '')), None)
    return mid


def get(mid) -> dict | None:
    try:
        mid = int(mid)
    except (TypeError, ValueError):
        return None
    rec = _cache().items.get(mid)
    return dict(rec) if rec else None


def by_official(appid: str, official_id: str) -> int | None:
    if not official_id:
        return None
    return _cache().official.get((str(appid or ''), official_id))


def set_official(mid: int, appid: str, official_id: str) -> None:
    c = _cache()
    rec = c.items.get(mid)
    if rec is None or not official_id:
        return
    rec['_official'] = official_id
    rec['_appid'] = str(appid or '')
    c.official[(str(appid or ''), official_id)] = mid


def public(rec: dict) -> dict:
    """去掉内部字段后的 get_msg 返回值。"""
    return {k: v for k, v in rec.items() if not k.startswith('_')}


def clear() -> None:
    c = _cache()
    c.items.clear()
    c.official.clear()
