"""被动消息池(参考 LGTBot_ElainaBot 的 mod/messaging/quota.py,按 PB 的需要裁剪)。

官方的被动回复要带触发消息的 msg_id:群聊每个 msg_id 可回 5 次、单聊 4 次,60 分钟内有效。Overflow 发来的
回复不带 msg_id,但被动回复不必对应到具体的触发消息 —— 池里任何一条有效凭证都能用。所以每个目标一个池
(群 ``g:<group_openid>``、私聊 ``u:<openid>``),收到的每条消息都登记进去,发送时取最快过期、还有次数的那条。

  · 引用某条消息的回复优先用这条消息自己的凭证,与官方文档里引用触发消息的用法一致
  · 同一 msg_id 不重复登记,重复登记不重置已用次数(重置会导致超额回复被平台拒绝)
  · 有效期按 60 分钟减 60 秒计:平台从消息发出时起算,我们从收到时起算
  · 每个池最多 32 条,超出时淘汰最早登记的
  · 平台判凭证失效时移出池子、换下一条重试(见 DEAD_CODES);池里没有可用凭证时由调用方改推主动消息
  · 池放在 state.persistent() 上,热重载不丢;重启后丢失的凭证按池空处理
"""

from __future__ import annotations

import time

from .. import state

QUOTA_GROUP = 5
QUOTA_DM = 4
TTL = 3540.0
POOL_MAX = 32

# 凭证本身失效(过期、无效、次数或时间超限):移出池子换下一条
DEAD_CODES = frozenset({40034005, 304103, 40034024, 40034025, 40034026, 40034027, 40034128})


def group_key(group_openid: str) -> str:
    return f'g:{group_openid}'


def user_key(openid: str) -> str:
    return f'u:{openid}'


def quota_of(key: str) -> int:
    return QUOTA_DM if key.startswith('u:') else QUOTA_GROUP


def _pools() -> dict[str, list[dict]]:
    return state.slot('passive_pools', dict)


def _live(key: str, now: float) -> list[dict]:
    pools = _pools()
    pool = [r for r in pools.get(key, []) if r['expires_at'] > now]
    if pool:
        pools[key] = pool
    else:
        pools.pop(key, None)
    return pool


def register(key: str, msg_id: str, appid: str = '', *, now: float | None = None) -> None:
    if not key or not msg_id:
        return
    now = time.time() if now is None else now
    pool = _live(key, now)
    if any(r['msg_id'] == msg_id for r in pool):
        return
    pool.append({'msg_id': msg_id, 'count': 0, 'expires_at': now + TTL, 'appid': str(appid or '')})
    del pool[:-POOL_MAX]
    _pools()[key] = pool


def acquire(key: str, *, prefer: str = '', now: float | None = None) -> dict | None:
    """取最快过期、还有次数的凭证并用掉一次;没有返回 None。返回的是池里那条记录的副本。
    prefer 是优先使用的 msg_id,它不在池里或次数用完时照常挑选。"""
    now = time.time() if now is None else now
    quota = quota_of(key)
    open_refs = [r for r in _live(key, now) if r['count'] < quota]
    if not open_refs:
        return None
    ref = min(open_refs, key=lambda r: (r['msg_id'] != prefer, r['expires_at']))
    ref['count'] += 1
    return dict(ref)


def drop(key: str, msg_id: str) -> None:
    pools = _pools()
    pool = [r for r in pools.get(key, []) if r['msg_id'] != msg_id]
    if pool:
        pools[key] = pool
    else:
        pools.pop(key, None)


def remaining(key: str, *, now: float | None = None) -> int:
    now = time.time() if now is None else now
    quota = quota_of(key)
    return sum(max(0, quota - r['count']) for r in _live(key, now))


def snapshot(*, now: float | None = None) -> list[dict]:
    """面板用:每个池的凭证数与剩余次数。"""
    now = time.time() if now is None else now
    out = []
    for key in list(_pools()):
        pool = _live(key, now)
        if pool:
            out.append({'key': key, 'refs': len(pool), 'remaining': remaining(key, now=now),
                        'next_expire': min(r['expires_at'] for r in pool)})
    return out


def clear() -> None:
    _pools().clear()
