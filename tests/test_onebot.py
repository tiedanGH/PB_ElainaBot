"""OneBot 端点:握手校验、Overflow 的启动序列、应答格式、发消息与事件推送、连接顶替。"""

import asyncio
import json
import socket

import aiohttp
import pytest

from conftest import APPID, OTHER_APPID, ROBOT_QQ, bind_user, free_port, group_event, pass_reply, serve_group, set_config

GID = 'GROUPOPENID0001'


@pytest.fixture
async def server(env, monkeypatch):
    onebot = env.m('onebot.server')
    monkeypatch.setattr(onebot, '_READY_DELAY', 0.05)
    monkeypatch.setattr(onebot, '_RECONNECT_GRACE', 0.2)
    set_config(env, onebot_port=free_port(), onebot_token='secret-token')
    await onebot.start()
    yield onebot
    await onebot.stop()


def url(env, appid=APPID, token='secret-token'):
    port = env.m('config').get()['onebot_port']
    return f'ws://127.0.0.1:{port}/onebot/{appid}' + (f'?access_token={token}' if token else '')


async def call(ws, action, params=None, echo=None):
    req = {'action': action, 'echo': echo if echo is not None else action}
    if params is not None:
        req['params'] = params
    await ws.send_str(json.dumps(req))
    while True:
        msg = json.loads((await ws.receive(timeout=5)).data)
        if 'echo' in msg and msg['echo'] == req['echo']:
            return msg


async def test_handshake_checks(env, server):
    async with aiohttp.ClientSession() as s:
        for target, status in ((url(env, token='wrong'), 401), (url(env, token=''), 401),
                               (url(env, appid=OTHER_APPID), 403)):
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await s.ws_connect(target)
            assert e.value.status == status
        env.bot_cfgs[APPID]['robot_qq'] = ''
        try:
            with pytest.raises(aiohttp.WSServerHandshakeError) as e:
                await s.ws_connect(url(env))
            assert e.value.status == 403
        finally:
            env.bot_cfgs[APPID]['robot_qq'] = ROBOT_QQ
        ws = await s.ws_connect(url(env, token=''), headers={'Authorization': 'Bearer secret-token'})
        assert not ws.closed and server.connected(APPID)
        await ws.close()


async def test_overflow_startup_sequence(env, server):
    serve_group(env)
    bind_user(env, 'USEROPENID000001', '10001', '甲')
    env.m('store').note_member(APPID, GID, 'USEROPENID000001', '甲名片', 'admin')
    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect(url(env))
        r = await call(ws, 'get_version_info', echo=0)
        assert r['status'] == 'ok' and r['echo'] == 0 and r['data']['protocol_version'] == 'v11'
        assert r['data']['app_name'] == 'pb-onebot'
        r = await call(ws, 'get_login_info', echo=1)
        assert r['data']['user_id'] == int(ROBOT_QQ) and isinstance(r['data']['nickname'], str)
        r = await call(ws, 'get_friend_list', echo=2)
        assert r['data'] == [{'user_id': 10001, 'nickname': '甲', 'remark': ''}]
        r = await call(ws, 'get_group_list', {'no_cache': False}, echo=3)
        assert r['data'] == [{'group_id': 123456789, 'group_name': '测试群', 'member_count': 42, 'max_member_count': 0}]
        conn = server.get(APPID)
        assert not conn.ready(), '启动序列走完之前不推事件'
        r = await call(ws, 'get_group_member_list', {'group_id': 123456789, 'no_cache': False}, echo=4)
        members = {m['user_id']: m for m in r['data']}
        assert set(members) == {10001, int(ROBOT_QQ)}
        assert members[10001]['card'] == '甲名片' and members[10001]['role'] == 'admin'
        assert members[int(ROBOT_QQ)]['shut_up_timestamp'] == 0 and members[10001]['unfriendly'] is False
        await asyncio.sleep(0.1)
        assert conn.ready()
        r = await call(ws, 'get_group_member_info', {'group_id': 123456789, 'user_id': 10001}, echo=5)
        assert r['data']['nickname'] == '甲名片'
        r = await call(ws, 'get_group_info', {'group_id': 987654}, echo=6)
        assert r['status'] == 'failed'
        r = await call(ws, 'get_stranger_info', {'user_id': 10001}, echo=7)
        assert r['data']['nickname'] == '甲'
        r = await call(ws, 'set_group_kick', {'group_id': 1}, echo=8)
        assert (r['status'], r['retcode']) == ('failed', 1404)
        await ws.close()


async def test_send_actions_reply_immediately_and_process_in_background(env, server):
    serve_group(env)
    bind_user(env, 'USEROPENID000001', '10001', '甲')
    env.llm.responder = lambda *a: 'garbage'
    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect(url(env))
        r = await call(ws, 'send_group_msg', {'group_id': 123456789, 'message': [{'type': 'text', 'data': {'text': '结果'}}],
                                              'auto_escape': False})
        assert r['status'] == 'ok' and isinstance(r['data']['message_id'], int)
        mid = r['data']['message_id']
        r = await call(ws, 'get_msg', {'message_id': mid})
        assert r['data']['message_id'] == mid and r['data']['sender']['user_id'] == int(ROBOT_QQ) and r['data']['time']
        r = await call(ws, 'send_group_msg', {'group_id': 55555555, 'message': 'x'})
        assert r['status'] == 'failed'
        r = await call(ws, 'send_private_msg', {'user_id': 10001, 'message': [{'type': 'text', 'data': {'text': '私聊'}}]})
        assert r['status'] == 'ok'
        r = await call(ws, 'send_private_msg', {'user_id': 20002, 'message': 'x'})
        assert r['status'] == 'failed'
        r = await call(ws, 'send_group_forward_msg', {'group_id': 123456789, 'messages': []})
        assert r['status'] == 'failed'
        nodes = [{'type': 'node', 'data': {'user_id': 1, 'name': '甲', 'content': [{'type': 'text', 'data': {'text': '长输出'}}]}}]
        r = await call(ws, 'send_group_forward_msg', {'group_id': 55555555, 'messages': nodes})
        assert r['status'] == 'failed'
        for action, key, value in (('send_group_forward_msg', 'group_id', 123456789), ('send_private_forward_msg', 'user_id', 10001)):
            r = await call(ws, action, {key: value, 'messages': nodes, 'source': '运行结果'})
            assert r['status'] == 'ok' and isinstance(r['data']['message_id'], int)
        r = await call(ws, 'get_msg', {'message_id': r['data']['message_id']})
        assert r['data']['message'] == [{'type': 'text', 'data': {'text': '[转发消息]'}}]
        for _ in range(50):
            await asyncio.sleep(0.02)
            if len(env.m('outbound.outbox').recent(10)) >= 8:
                break
        entries = env.m('outbound.outbox').recent(10)
        notices = [e['content'] for e in entries if e['origin'] == 'plugin']
        assert notices == [env.m('prompts').AUDIT_UNAVAILABLE] * 4
        assert sorted(e['kind'] for e in entries if e['status'] == 'blocked') == ['forward', 'forward', 'text', 'text']
        await ws.close()


async def test_reply_from_pb_quotes_the_command_message(env, server):
    """收到指令 → 推给 PB → PB 引用回复(Overflow 把整数消息 ID 写成字符串)→ 官方引用触发消息。"""
    set_config(env, dry_run=False)
    serve_group(env)
    bind_user(env)
    env.llm.responder = pass_reply
    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect(url(env))
        await env.m('dispatcher.inbound').handle(group_event(env, content='/pb help', msg_id='TRIGGER', ref='REFIDX_abc'))
        event = json.loads((await ws.receive(timeout=5)).data)
        r = await call(ws, 'send_group_msg', {'group_id': event['group_id'], 'message': [
            {'type': 'reply', 'data': {'id': str(event['message_id'])}}, {'type': 'text', 'data': {'text': '帮助'}}]})
        assert r['status'] == 'ok'
        for _ in range(50):
            await asyncio.sleep(0.02)
            if env.sender.sent:
                break
        sent = env.sender.sent[0]
        assert (sent['content'], sent['msg_id'], sent['message_reference_id']) == ('帮助', 'TRIGGER', 'REFIDX_abc')
        await ws.close()


async def test_push_event_waits_for_ready_and_strips_echo(env, server):
    async with aiohttp.ClientSession() as s:
        ws = await s.ws_connect(url(env))
        ok = await server.push_event(APPID, {'post_type': 'message', 'echo': 'x', 'self_id': 1})
        assert ok
        msg = json.loads((await ws.receive(timeout=5)).data)
        assert msg['post_type'] == 'message' and 'echo' not in msg
        assert await server.push_event(OTHER_APPID, {'post_type': 'message'}) is False
        await ws.close()


async def test_new_connection_replaces_old(env, server):
    async with aiohttp.ClientSession() as s:
        first = await s.ws_connect(url(env))
        second = await s.ws_connect(url(env))
        msg = await first.receive(timeout=5)
        assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING)
        assert server.get(APPID) is not None and server.connected(APPID)
        await second.close()
        for _ in range(20):
            await asyncio.sleep(0.02)
            if not server.connected(APPID):
                break
        assert not server.connected(APPID)


async def test_restart_frees_port(env, server):
    port = env.m('config').get()['onebot_port']
    await server.stop()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', port))
    await server.start()
    assert server.status()['running']
