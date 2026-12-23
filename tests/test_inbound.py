"""消息入口:凭证登记、准入与拒绝提示、PB 指令识别与转发的事件格式、本插件指令。"""

import asyncio
import re

import pytest

from conftest import APPID, OTHER_APPID, OWNER, PLUGIN_NAME, ROBOT_QQ, bind_user, c2c_event, group_event, serve_group, set_config

GID = 'GROUPOPENID0001'


@pytest.fixture
def pushed(env, monkeypatch):
    onebot = env.m('onebot.server')
    class Events(list):
        pass
    events = Events()
    state = {'connected': True}

    async def push(appid, event):
        events.append(event)
        return True
    monkeypatch.setattr(onebot, 'push_event', push)
    monkeypatch.setattr(onebot, 'connected', lambda appid: state['connected'])
    monkeypatch.setattr(onebot, 'self_id', lambda appid: int(ROBOT_QQ))
    events.state = state
    return events


def notices(env):
    return [e['content'] for e in env.m('outbound.outbox').recent(50) if e['origin'] == 'plugin']


async def test_refusal_notices_follow_admission(env, pushed):
    inbound, prompts = env.m('dispatcher.inbound'), env.m('prompts')
    await inbound.handle(group_event(env, content='/pb help'))
    await inbound.handle(group_event(env, content='随便聊聊'))
    await inbound.handle(group_event(env, content='/other cmd'))
    assert notices(env) == [prompts.REFUSE_NOT_WHITELISTED], 'PB 指令回提示,闲聊与其他 / 指令不回'
    assert env.m('outbound.pool').remaining(env.m('outbound.pool').group_key(GID)) == 15, '每条消息都登记了被动凭证'
    await inbound.handle(group_event(env, content='', et='GROUP_AT_MESSAGE_CREATE'))
    assert notices(env)[0] == prompts.REFUSE_NOT_WHITELISTED, '@bot 也回提示'
    from conftest import set_config
    set_config(env, group_whitelist=[GID])
    await inbound.handle(group_event(env, content='/pb help'))
    assert notices(env)[0] == prompts.REFUSE_GROUP_UNBOUND
    serve_group(env, proactive=False)
    await inbound.handle(group_event(env, content='/pb help'))
    assert notices(env)[0] == prompts.REFUSE_NO_PROACTIVE
    serve_group(env, full=False)
    await inbound.handle(group_event(env, content='/pb help', et='GROUP_AT_MESSAGE_CREATE'))
    assert notices(env)[0] == prompts.REFUSE_NOT_FULL
    assert pushed == []


async def test_unknown_group_state_is_refreshed_from_platform(env, pushed):
    serve_group(env)
    env.sender.records.pop(GID)
    env.sender.bot_states[GID] = {'recv_msg_setting': 'all', 'allow_proactive_msg': True}
    bind_user(env)
    await env.m('dispatcher.inbound').handle(group_event(env, content='/pb help', et='GROUP_AT_MESSAGE_CREATE'))
    assert env.sender.state_queries == [GID] and len(pushed) == 1


async def test_unbound_user_and_offline_pb(env, pushed):
    inbound, prompts = env.m('dispatcher.inbound'), env.m('prompts')
    serve_group(env)
    await inbound.handle(group_event(env, content='/run 项目', username='新人'))
    assert notices(env) == [prompts.NEED_BIND]
    assert env.m('store').unbound(APPID)[0]['nickname'] == '新人'
    bind_user(env)
    pushed.state['connected'] = False
    await inbound.handle(group_event(env, content='/run 项目'))
    assert notices(env)[0] == prompts.PB_OFFLINE and pushed == []


async def test_forwarded_group_event_format(env, pushed):
    serve_group(env)
    bind_user(env, 'USEROPENID000001', '10001', '甲')
    bind_user(env, 'USEROPENID000002', '10002', '乙')
    mentions = [{'id': 'BOTID', 'is_you': True, 'bot': True}, {'id': 'USEROPENID000002', 'member_openid': 'USEROPENID000002', 'username': '乙'},
                {'id': 'USEROPENID000003', 'member_openid': 'USEROPENID000003', 'username': '丙'}]
    ev = group_event(env, content='<@BOTVIRTUAL> /PB run <@USEROPENID000002> <@USEROPENID000003> 参数', et='GROUP_AT_MESSAGE_CREATE',
                     mentions=mentions, username='甲名片', role='admin',
                     attachments=[{'content_type': 'image/png', 'url': 'multimedia.nt.qq.com.cn/download?a=1&amp;b=2'}])
    await env.m('dispatcher.inbound').handle(ev)
    assert len(pushed) == 1 and notices(env) == []
    e = pushed[0]
    assert (e['post_type'], e['message_type'], e['sub_type']) == ('message', 'group', 'normal')
    assert e['self_id'] == int(ROBOT_QQ) and e['group_id'] == 123456789 and e['user_id'] == 10001
    assert isinstance(e['message_id'], int) and 'echo' not in e
    assert e['sender'] == {'user_id': 10001, 'nickname': '甲名片', 'card': '甲名片', 'sex': 'unknown', 'age': 0,
                           'area': '', 'level': '', 'role': 'admin', 'title': ''}
    assert e['message'] == [
        {'type': 'text', 'data': {'text': '#PB run '}}, {'type': 'at', 'data': {'qq': '10002'}},
        {'type': 'text', 'data': {'text': ' '}}, {'type': 'text', 'data': {'text': '@丙'}},
        {'type': 'text', 'data': {'text': ' 参数'}},
        {'type': 'image', 'data': {'file': 'https://multimedia.nt.qq.com.cn/download?a=1&b=2',
                                   'url': 'https://multimedia.nt.qq.com.cn/download?a=1&b=2'}}]
    rec = env.m('onebot.msgcache').get(e['message_id'])
    assert rec['_official'] == ev.message_id and rec['group_id'] == 123456789


async def test_not_forwarded_messages(env, pushed):
    serve_group(env)
    bind_user(env)
    inbound = env.m('dispatcher.inbound')
    for text in ('run python print(1)', '##项目', '#pb help', '/绑定', '/绑定 10001', '/绑定群 123456', 'pb help'):
        await inbound.handle(group_event(env, content=text))
    assert pushed == [] and notices(env) == []


async def test_quoted_message_becomes_reply_segment(env, pushed):
    serve_group(env)
    bind_user(env)
    quoted = [{'author': {'id': 'USEROPENID000001', 'member_openid': 'USEROPENID000001', 'username': '甲'},
               'content': '看这张图', 'attachments': [{'content_type': 'image/jpeg', 'url': 'https://img.qq.com/a.jpg'}]}]
    await env.m('dispatcher.inbound').handle(group_event(env, content='/f add 名字', msg_elements=quoted))
    seg = pushed[0]['message'][0]
    assert seg['type'] == 'reply'
    rec = env.m('onebot.msgcache').get(seg['data']['id'])
    assert rec['user_id'] == 10001 and rec['time'] and rec['sender']['user_id'] == 10001
    assert rec['message'][-1] == {'type': 'image', 'data': {'file': 'https://img.qq.com/a.jpg', 'url': 'https://img.qq.com/a.jpg'}}


async def test_reference_of_received_message_is_kept_but_hidden_from_pb(env, pushed):
    serve_group(env)
    bind_user(env)
    inbound, msgcache = env.m('dispatcher.inbound'), env.m('onebot.msgcache')
    await inbound.handle(group_event(env, content='/pb help', ref='REFIDX_g'))
    await inbound.handle(c2c_event(env, content='/pb help', ref='REFIDX_u'))
    records = [msgcache.get(e['message_id']) for e in pushed]
    assert [(r['_ref'], r['_chat']) for r in records] == [('REFIDX_g', f'g:{GID}'), ('REFIDX_u', 'u:USEROPENID000001')]
    assert 'REFIDX' not in str(pushed)


@pytest.mark.parametrize('make', [group_event, c2c_event])
async def test_notices_quote_the_message_that_triggered_them(env, pushed, make):
    set_config(env, dry_run=False)
    serve_group(env)
    inbound = env.m('dispatcher.inbound')
    await inbound.handle(make(env, content='/pb help', msg_id='M1'))
    await inbound.handle(make(env, content='/pb help', msg_id='M2', ref='REFIDX_2'))
    assert [(c['msg_id'], c.get('message_reference_id')) for c in env.sender.sent] == [('M1', None), ('M2', 'REFIDX_2')]


async def test_private_messages(env, pushed):
    inbound, prompts = env.m('dispatcher.inbound'), env.m('prompts')
    await inbound.handle(c2c_event(env, content='/pb help'))
    assert notices(env) == [prompts.NEED_BIND]
    bind_user(env)
    await inbound.handle(c2c_event(env, content='/run 项目'))
    await inbound.handle(c2c_event(env, content='你好'))
    assert len(pushed) == 1
    e = pushed[0]
    assert (e['message_type'], e['sub_type'], e['user_id']) == ('private', 'friend', 10001) and 'group_id' not in e
    assert e['message'] == [{'type': 'text', 'data': {'text': '#run 项目'}}]


async def test_unserved_bot_is_ignored(env, pushed):
    env.app.plugin_manager.bindings = {PLUGIN_NAME: [OTHER_APPID]}
    env.m('framework').reset_bound_cache()
    await env.m('dispatcher.inbound').handle(group_event(env, content='/pb help'))
    assert notices(env) == [] and env.m('outbound.pool').snapshot() == []
    env.app.plugin_manager.bindings = {}
    env.m('framework').reset_bound_cache()
    assert env.m('framework').served_appids() == frozenset(), '没绑定机器人时不服务任何机器人'


async def test_interceptor_never_blocks_dispatch(env, pushed):
    serve_group(env)
    bind_user(env)
    r = await env.m('dispatcher.commands').on_message(group_event(env, content='/pb help'))
    assert r is False
    for _ in range(20):
        await asyncio.sleep(0.01)
        if pushed:
            break
    assert len(pushed) == 1


async def test_bind_group_command(env, pushed):
    commands, prompts, store = env.m('dispatcher.commands'), env.m('prompts'), env.m('store')
    pattern = re.compile(r'^/?绑定群(?:\s+(?P<no>\S+))?\s*$', re.DOTALL)
    ev = group_event(env, author=OWNER, content='/绑定群 123456789')
    await commands.bind_group(ev, pattern.search('/绑定群 123456789'))
    assert store.group_by_openid(APPID, GID)['group_no'] == '123456789'
    assert notices(env)[0] == prompts.GROUP_BIND_OK
    await commands.bind_group(group_event(env, author=OWNER, content='/绑定群 12ab'), pattern.search('/绑定群 12ab'))
    assert notices(env)[0] == prompts.GROUP_BIND_BAD
    other = group_event(env, gid='GROUPOPENID0002', author=OWNER, content='/绑定群 123456789')
    await commands.bind_group(other, pattern.search('/绑定群 123456789'))
    assert notices(env)[0] == prompts.GROUP_BIND_CONFLICT
