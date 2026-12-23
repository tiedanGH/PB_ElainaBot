"""被动消息池与整数消息 ID 缓存。"""


def test_pool_picks_soonest_expiring_and_counts_uses(env):
    pool = env.m('outbound.pool')
    key = pool.group_key('G1')
    pool.register(key, 'M1', now=1000)
    pool.register(key, 'M2', now=1100)
    picks = [pool.acquire(key, now=1200)['msg_id'] for _ in range(5)]
    assert picks == ['M1'] * 5, '先用最快过期的那条,每条 5 次'
    assert pool.acquire(key, now=1200)['msg_id'] == 'M2'
    assert pool.remaining(key, now=1200) == 4


def test_pool_prefers_the_quoted_message(env):
    pool = env.m('outbound.pool')
    key = pool.user_key('U1')
    pool.register(key, 'M1', now=1000)
    pool.register(key, 'M2', now=1100)
    picks = [pool.acquire(key, prefer='M2', now=1200)['msg_id'] for _ in range(5)]
    assert picks == ['M2'] * 4 + ['M1'], '次数用完后照常挑选'
    assert pool.acquire(key, prefer='别的消息', now=1200)['msg_id'] == 'M1'


def test_pool_dedupes_and_keeps_counts(env):
    pool = env.m('outbound.pool')
    key = pool.user_key('U1')
    pool.register(key, 'M1', now=0)
    pool.acquire(key, now=1)
    pool.register(key, 'M1', now=2)
    assert pool.remaining(key, now=3) == 3, '私聊每条 4 次,重复登记不重置已用次数'


def test_pool_expiry_cap_and_drop(env):
    pool = env.m('outbound.pool')
    key = pool.group_key('G2')
    pool.register(key, 'OLD', now=0)
    assert pool.acquire(key, now=pool.TTL + 1) is None, '59 分钟后过期'
    for i in range(40):
        pool.register(key, f'M{i}', now=100 + i)
    assert len(env.m('state').persistent().passive_pools[key]) == pool.POOL_MAX
    assert pool.acquire(key, now=200)['msg_id'] == 'M8', '超出上限淘汰最早登记的'
    pool.drop(key, 'M8')
    assert pool.acquire(key, now=200)['msg_id'] == 'M9'


def test_msgcache_roundtrip_and_eviction(env):
    msgcache = env.m('onebot.msgcache')
    a = msgcache.put({'message_type': 'group', 'message': []}, official_id='OFF1', appid='A')
    b = msgcache.put({'message_type': 'group', 'message': []}, appid='A')
    assert a != b and 0 < a < 2 ** 31 and 0 < b < 2 ** 31
    assert msgcache.get(a)['message_id'] == a and msgcache.by_official('A', 'OFF1') == a
    msgcache.set_official(b, 'A', 'OFF2')
    assert msgcache.by_official('A', 'OFF2') == b
    c = msgcache.put({'message': []}, appid='A', chat='g:G', ref='REFIDX_1')
    assert (msgcache.get(c)['_chat'], msgcache.get(c)['_ref']) == ('g:G', 'REFIDX_1')
    assert not any(k.startswith('_') for mid in (b, c) for k in msgcache.public(msgcache.get(mid)))
    for _ in range(msgcache.CAPACITY):
        msgcache.put({'message': []})
    assert msgcache.get(a) is None and msgcache.by_official('A', 'OFF1') is None
