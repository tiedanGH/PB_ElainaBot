"""用户自助绑定:验证接口的调用与判断、/绑定 的各种结果、绑定按钮。"""

import asyncio
import sqlite3

import pytest
from aiohttp import web

from conftest import APPID, ROBOT_QQ, bind_user, c2c_event, group_event, serve_group, set_config

GID = 'GROUPOPENID0001'
USER = 'USEROPENID000001'


@pytest.fixture
def binding(env):
    return env.m('dispatcher.binding')


@pytest.fixture
def asked(binding, monkeypatch):
    """替换验证接口:asked.same 是两边头像一致的 (openid, QQ 号),asked.default 是没有自己头像的 QQ 号。"""
    class Asked(list):
        same = set()
        default = set()
        error = None
    calls = Asked()

    async def ask(appid, openid, qq):
        calls.append((appid, openid, qq))
        await asyncio.sleep(0)
        if calls.error:
            raise binding.ServiceError(calls.error)
        return (openid, qq) in calls.same or (openid == binding._NOBODY and qq in calls.default)
    monkeypatch.setattr(binding, 'ask', ask)
    return calls


async def say(env, text, **kw):
    """用户发一条 /绑定 消息,返回机器人回复的那条出站记录(没有回复时是 None)。"""
    private = kw.pop('private', False)
    before = len(env.m('outbound.outbox').recent(300))
    await env.m('dispatcher.commands').bind_user((c2c_event if private else group_event)(env, content=text, **kw), None)
    after = env.m('outbound.outbox').recent(300)
    return after[0] if len(after) > before else None


# ──────── 指令识别 ──────────────────────────────────────────────────────

@pytest.mark.parametrize('text, arg', [
    ('/绑定', ''), ('/绑定 ', ''), ('绑定', ''), ('/绑定 10001', '10001'), ('/绑定10001', '10001'), ('/绑定\u300010001 ', '10001'),
    ('绑定 10001', '10001'), ('绑定10001', '10001'), ('/绑定 小明 10001', '小明 10001'), ('/绑定\n10001', '10001'),
    ('绑定 一下', None), ('绑定手机号', None), ('/绑定用户 10001', None), ('/绑定群 10001', None), ('绑定群 10001', None), ('/绑定群', None),
    ('说一下绑定 10001', None),
])
def test_bind_argument(env, text, arg):
    router = env.m('dispatcher.router')
    assert router.bind_argument(text) == arg
    assert router.is_own_command(text) is (arg is not None or text.lstrip('/').startswith('绑定群'))


async def test_chat_that_only_matches_with_added_slash_is_ignored(env, asked):
    assert await say(env, '绑定 一下') is None and asked == []


# ──────── 绑定流程 ──────────────────────────────────────────────────────

async def test_matching_user_is_bound(env, binding, asked):
    prompts, store = env.m('prompts'), env.m('store')
    asked.same = {(USER, '10001')}
    r = await say(env, '<@BOTVIRTUAL> /绑定 10001', union='UNION1', mentions=[{'id': 'BOTID', 'is_you': True, 'bot': True}])
    assert r['content'] == prompts.BIND_OK and r['buttons'] == [prompts.PROFILE_BUTTON]
    assert asked == [(APPID, USER, '10001'), (APPID, binding._NOBODY, '10001')], '一致后再核对这个号有没有自己的头像'
    row = store.user_by_qq(APPID, '10001')
    assert (row['openid'], row['member_openid'], row['union_openid'], row['nickname'], row['source']) == (USER, USER, 'UNION1', '玩家甲', 'self')
    assert store.unbound(APPID) == []
    assert store.user_for_event(APPID, 'C2COPENID', 'UNION1', 'private')['qq'] == '10001', '私聊按 union_openid 认出同一个人'


async def test_private_binding_keeps_private_openid(env, asked):
    asked.same = {(USER, '10001')}
    assert (await say(env, '/绑定 10001', private=True))['content'] == env.m('prompts').BIND_OK
    row = env.m('store').user_by_qq(APPID, '10001')
    assert (row['c2c_openid'], row['member_openid']) == (USER, '')


async def test_mismatch_and_default_avatar_are_refused(env, asked):
    prompts, store = env.m('prompts'), env.m('store')
    r = await say(env, '/绑定 10001')
    assert r['content'] == prompts.BIND_MISMATCH and r['buttons'] == [prompts.BIND_BUTTON] and len(asked) == 1
    asked.same, asked.default = {(USER, '10002')}, {'10002'}
    r = await say(env, '/绑定 10002')
    assert r['content'] == prompts.BIND_UNCLEAR and store.users(APPID) == []


async def test_service_failure_never_binds_and_is_not_counted(env, binding, asked):
    prompts, store = env.m('prompts'), env.m('store')
    asked.error = 'HTTP 502'
    for _ in range(binding.DAILY_LIMIT + 1):
        assert (await say(env, '/绑定 10001'))['content'] == prompts.BIND_UNAVAILABLE
    asked.error, asked.same = None, {(USER, '10001')}
    assert (await say(env, '/绑定 10001'))['content'] == prompts.BIND_OK and store.user_by_qq(APPID, '10001')


async def test_second_check_failing_does_not_bind(env, binding, monkeypatch):
    async def ask(appid, openid, qq):
        if openid == binding._NOBODY:
            raise binding.ServiceError('超时')
        return True
    monkeypatch.setattr(binding, 'ask', ask)
    assert (await say(env, '/绑定 10001'))['content'] == env.m('prompts').BIND_UNAVAILABLE
    assert env.m('store').users(APPID) == []


async def test_daily_limit_counts_failures_per_user(env, binding, asked, monkeypatch):
    prompts, store = env.m('prompts'), env.m('store')
    for i in range(binding.DAILY_LIMIT):
        assert (await say(env, f'/绑定 1000{i}'))['content'] == prompts.BIND_MISMATCH
    n = len(asked)
    assert (await say(env, '/绑定 10009'))['content'] == prompts.BIND_LIMITED and len(asked) == n, '超过次数后不再请求接口'
    assert (await say(env, '/绑定 10009', author='USEROPENID000002'))['content'] == prompts.BIND_MISMATCH, '各人分开计算'
    monkeypatch.setattr(store, 'today', lambda ts=None: '2099-01-01')
    assert (await say(env, '/绑定 10009'))['content'] == prompts.BIND_MISMATCH, '第二天重新计算'


async def test_one_check_at_a_time_and_recheck_after_waiting(env, binding, monkeypatch):
    prompts, store = env.m('prompts'), env.m('store')
    gate, started = asyncio.Event(), asyncio.Event()

    async def ask(appid, openid, qq):
        started.set()
        await gate.wait()
        return openid != binding._NOBODY
    monkeypatch.setattr(binding, 'ask', ask)
    first = asyncio.create_task(binding.bind(env.m('dispatcher.inbound').snapshot(group_event(env, content='/绑定 10001')), '10001'))
    await started.wait()
    assert (await say(env, '/绑定 10001'))['content'] == prompts.BIND_RUNNING
    bind_user(env, 'OTHEROPENID00001', '10001')
    gate.set()
    assert (await first)[0] == prompts.BIND_TAKEN, '验证期间被别人占用的 QQ 号不能再绑'
    assert store.user_by_qq(APPID, '10001')['openid'] == 'OTHEROPENID00001'
    assert (await say(env, '/绑定 10002'))['content'] == prompts.BIND_OK, '上一次结束后可以再验证'


async def test_bound_during_check_from_panel(env, binding, monkeypatch):
    async def ask(appid, openid, qq):
        if openid != binding._NOBODY:
            bind_user(env, USER, '10005')
        return openid != binding._NOBODY
    monkeypatch.setattr(binding, 'ask', ask)
    assert (await say(env, '/绑定 10001'))['content'] == env.m('prompts').BIND_ALREADY
    assert [u['qq'] for u in env.m('store').users(APPID)] == ['10005']


async def test_refused_before_asking(env, asked):
    prompts, store = env.m('prompts'), env.m('store')
    bind_user(env, 'OTHEROPENID00001', '10001')
    set_config(env, protected_qq='10002\n10003')
    assert (await say(env, '/绑定 10001'))['content'] == prompts.BIND_TAKEN
    assert (await say(env, '/绑定 10003'))['content'] == prompts.BIND_PROTECTED
    assert (await say(env, f'/绑定 {ROBOT_QQ}'))['content'] == prompts.BIND_PROTECTED, '机器人自己的 QQ 号'
    for bad in ('/绑定', '/绑定 1234', '/绑定 abc', '/绑定 １０００１', '/绑定 1234567890123', '/绑定 10001 10002'):
        r = await say(env, bad)
        assert r['content'] == prompts.BIND_USAGE and r['buttons'] == [prompts.BIND_BUTTON], bad
    assert asked == [] and store.unbound(APPID)[0]['openid'] == USER
    bind_user(env, USER, '10009')
    r = await say(env, '/绑定 10010')
    assert r['content'] == prompts.BIND_ALREADY and r['buttons'] == [] and asked == [], '已绑定的不能自行改绑'


async def test_self_bind_can_be_switched_off(env, asked):
    set_config(env, self_bind=False)
    r = await say(env, '/绑定 10001')
    assert r['content'] == env.m('prompts').NEED_BIND_ADMIN and r['buttons'] == [] and asked == []


async def test_messages_from_other_bots_are_ignored(env, asked):
    ev = group_event(env, content='/绑定 10001')
    ev.is_bot = True
    await env.m('dispatcher.commands').bind_user(ev, None)
    assert asked == [] and env.m('outbound.outbox').recent() == []


# ──────── 未绑定用户的提示与按钮 ────────────────────────────────────────

async def test_unbound_user_gets_bind_button(env, monkeypatch):
    prompts = env.m('prompts')
    serve_group(env)
    set_config(env, dry_run=False)
    await env.m('dispatcher.inbound').handle(group_event(env, content='/pb help', msg_id='MSG1'))
    call = env.sender.sent[0]
    assert (call['target'], call['msg_id'], call['content'], call['msg_type']) == (GID, 'MSG1', prompts.NEED_BIND, 2)
    assert call['buttons'] == [[{'text': prompts.BIND_BUTTON, 'data': '/绑定 ', 'type': 2, 'style': 1}]]
    set_config(env, self_bind=False)
    await env.m('dispatcher.inbound').handle(group_event(env, content='/pb help'))
    assert env.sender.sent[1]['content'] == prompts.NEED_BIND_ADMIN and 'buttons' not in env.sender.sent[1]
    assert env.sender.sent[1]['msg_type'] == 0


async def test_profile_button_after_binding_reaches_pb(env, asked, monkeypatch):
    prompts, onebot, pushed = env.m('prompts'), env.m('onebot.server'), []

    async def push(appid, event):
        pushed.append(event)
        return True
    monkeypatch.setattr(onebot, 'push_event', push)
    monkeypatch.setattr(onebot, 'connected', lambda appid: True)
    monkeypatch.setattr(onebot, 'self_id', lambda appid: int(ROBOT_QQ))
    serve_group(env)
    set_config(env, dry_run=False)
    asked.same = {(USER, '10001')}
    await say(env, '/绑定 10001')
    call = env.sender.sent[0]
    assert (call['content'], call['msg_type']) == (prompts.BIND_OK, 2)
    [[button]] = call['buttons']
    assert button == {'text': prompts.PROFILE_BUTTON, 'data': '/pb profile', 'type': 2, 'style': 1}
    await env.m('dispatcher.inbound').handle(group_event(env, content='<@BOTVIRTUAL> ' + button['data']))
    assert pushed[0]['user_id'] == 10001 and pushed[0]['message'] == [{'type': 'text', 'data': {'text': '#pb profile'}}]


# ──────── 验证接口 ──────────────────────────────────────────────────────

@pytest.fixture
async def api(binding, monkeypatch):
    """本机假接口:api.reply 决定返回什么,api.queries 记录收到的参数。"""
    class Api:
        queries = []
        reply = staticmethod(lambda: web.json_response({'状态': True, '结果': '成功'}))
    Api.queries = []

    async def handle(request):
        Api.queries.append(dict(request.query))
        r = Api.reply()
        return await r if asyncio.iscoroutine(r) else r
    app = web.Application()
    app.router.add_get('/check', handle)
    app.router.add_get('/moved', lambda _: web.json_response({'状态': True, '结果': '成功'}))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(binding, 'API_URL', f'http://127.0.0.1:{port}/check')
    yield Api
    await runner.cleanup()


async def test_ask_reads_the_conclusion(binding, api):
    assert await binding.ask(APPID, USER, '10001') is True
    assert api.queries == [{'appid': APPID, 'openid': USER, 'qq': '10001'}]
    api.reply = lambda: web.Response(text='\ufeff{"状态": true, "结果": "失败", "相似度": "0.89%"}', content_type='text/html')
    assert await binding.ask(APPID, USER, '10001') is False, '不看返回的 Content-Type,也接受开头的 BOM'


@pytest.mark.parametrize('reply', [
    lambda: web.json_response({'状态': False, '结果': '成功'}),
    lambda: web.json_response({'状态': 'true', '结果': '成功'}),
    lambda: web.json_response({'状态': True, '结果': '维护中'}),
    lambda: web.json_response({'状态': True}),
    lambda: web.json_response(['成功']),
    lambda: web.json_response({'状态': True, '结果': '成功'}, status=500),
    lambda: web.Response(text='<html>成功</html>'),
    lambda: web.Response(body=b'\xff\xfe\x00'),
    lambda: web.Response(text='{"状态": true, "结果": "成功"}' + ' ' * 70000),
    lambda: web.Response(status=302, headers={'Location': '/moved'}),
])
async def test_ask_without_clear_conclusion(binding, api, reply):
    api.reply = reply
    with pytest.raises(binding.ServiceError):
        await binding.ask(APPID, USER, '10001')


async def test_ask_timeout_and_refused_connection(binding, api, monkeypatch):
    async def slow():
        await asyncio.sleep(1)
        return web.json_response({'状态': True, '结果': '成功'})
    api.reply = slow
    monkeypatch.setattr(binding, '_TIMEOUT', 0.1)
    with pytest.raises(binding.ServiceError):
        await binding.ask(APPID, USER, '10001')
    monkeypatch.setattr(binding, 'API_URL', 'http://127.0.0.1:1/check')
    with pytest.raises(binding.ServiceError):
        await binding.ask(APPID, USER, '10001')


# ──────── 绑定库 ────────────────────────────────────────────────────────

def test_old_database_gets_source_column(env):
    import os
    store, paths = env.m('store'), env.m('paths')
    path = paths.data_file(paths.DB_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    old = sqlite3.connect(path)
    old.executescript('''CREATE TABLE user_bindings (appid TEXT NOT NULL, openid TEXT NOT NULL, qq TEXT NOT NULL,
        union_openid TEXT NOT NULL DEFAULT '', member_openid TEXT NOT NULL DEFAULT '', c2c_openid TEXT NOT NULL DEFAULT '',
        nickname TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL, PRIMARY KEY (appid, openid));
        INSERT INTO user_bindings (appid, openid, qq, created, updated) VALUES ('1', 'OLDOPENID', '10001', 1, 1);''')
    old.close()
    assert store.user_by_qq('1', '10001')['source'] == 'panel'
    assert store.bind_user('1', 'NEWOPENID', '10002', source='self') == (True, '')
    store.close()
    assert store.user_by_qq('1', '10002')['source'] == 'self', '重新打开不重复加列'
    assert store.bind_user('1', 'NEWOPENID', '10003', force=True)[0] and store.user_by_qq('1', '10003')['source'] == 'panel'


def test_only_ascii_digits_are_qq_numbers(env):
    store = env.m('store')
    for bad in ('１０００１', '1000１', '10001\n1', '0123456', '1234', '1234567890123'):
        assert store.bind_user(APPID, 'OPENA', bad)[0] is False, bad
    ok, errors, _ = env.m('config').save({'protected_qq': '10001\n１０００２'})
    assert not ok and '１０００２' in errors['protected_qq']
    ok, _, new = env.m('config').save({'protected_qq': '10001  # 备注\n10002,10001'})
    assert ok and new['protected_qq'] == ['10001', '10002'] and env.m('config').load()['protected_qq'] == ['10001', '10002']
