"""出站管线:格式转换、审核、预演 / 真实发送、被动凭证与主动消息、拦截留档。"""

import base64
import io
import os
import time

import pytest
from PIL import Image

from conftest import APPID, OTHER_APPID, bind_user, pass_reply, reject_reply, serve_group, set_config, tiny_png

GID = 'GROUPOPENID0001'


def _b64(data: bytes) -> str:
    return 'base64://' + base64.b64encode(data).decode()


@pytest.fixture
def ob(env):
    return env.m('outbound.pipeline')


@pytest.fixture
def target(env, ob):
    serve_group(env)
    return ob.Target(APPID, 'group', GID, '123456789', '测试群')


async def test_compose_text_rewrites_hints_and_neutralizes(env, ob, target):
    out = await ob.compose(target, [{'type': 'text', 'data': {'text': '用 #pb help <qqbot-at-everyone/>'}}])
    assert out.kind == 'text' and out.text == '用 /pb help ＜qqbot-at-everyone/＞' and out.pb_text == out.text


async def test_compose_at_and_images(env, ob, target):
    bind_user(env, 'USEROPENID000001', '10001', '甲')
    msg = [{'type': 'reply', 'data': {'id': '5'}}, {'type': 'at', 'data': {'qq': '10001'}},
           {'type': 'at', 'data': {'qq': 'all'}}, {'type': 'at', 'data': {'qq': '99999'}},
           {'type': 'text', 'data': {'text': ' 结果：'}}, {'type': 'image', 'data': {'file': _b64(tiny_png())}}]
    out = await ob.compose(target, msg)
    assert out.kind == 'markdown' and len(out.images) == 1
    assert out.text.startswith('<qqbot-at-user id="USEROPENID000001" />@99999  结果：')
    assert out.pb_text == ' 结果：', '白名单与审核只看 PB 自己的文字'
    assert '![' not in ob.render_text(out) and '[图片 8×8]' in ob.render_text(out)
    assert '![#8px #8px](https://x/1.png)' in ob.render_text(out, ['https://x/1.png'])


@pytest.mark.parametrize('seg, notice', [
    ({'type': 'record', 'data': {'file': 'base64://AAAA'}}, 'MEDIA_UNSUPPORTED'),
    ({'type': 'video', 'data': {'file': 'base64://AAAA'}}, 'MEDIA_UNSUPPORTED'),
    ({'type': 'forward', 'data': {'id': '1'}}, 'FORWARD_UNSUPPORTED'),
    ({'type': 'image', 'data': {'file': 'file:///etc/passwd'}}, 'IMAGE_FAILED'),
])
async def test_compose_unsupported_becomes_notice(env, ob, target, seg, notice):
    out = await ob.compose(target, [{'type': 'text', 'data': {'text': 'x'}}, seg])
    assert out == getattr(env.m('prompts'), notice)


async def test_compose_gif_and_empty(env, ob, target):
    frames = [Image.new('RGB', (8, 8), (80 * i, 0, 0)) for i in range(3)]
    buf = io.BytesIO()
    frames[0].save(buf, 'GIF', save_all=True, append_images=frames[1:])
    assert await ob.compose(target, [{'type': 'image', 'data': {'file': _b64(buf.getvalue())}}]) == env.m('prompts').GIF_UNSUPPORTED
    assert await ob.compose(target, [{'type': 'face', 'data': {'id': '1'}}]) is None


async def test_dry_run_reviews_but_never_sends(env, ob, target):
    env.llm.responder = pass_reply
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': '运行结果 42'}},
                                      {'type': 'image', 'data': {'file': _b64(tiny_png())}}])
    assert entry['status'] == 'dry_run' and '运行结果 42' in entry['content'] and entry['thumbs'][0]
    assert env.sender.sent == [] and env.hosting.uploads == [] and len(env.llm.calls) == 1


async def test_real_send_uses_passive_ref_and_uploads_after_audit(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    env.m('outbound.pool').register(target.key, 'MSG1', APPID)
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': '图'}},
                                      {'type': 'image', 'data': {'file': _b64(tiny_png())}}], int_id=777)
    assert entry['status'] == 'sent' and entry['route'] == '被动'
    call = env.sender.sent[0]
    assert call['scope'] == 'group' and call['target'] == GID and call['msg_id'] == 'MSG1'
    assert call['msg_type'] == 2 and call['skip_suffix'] is True
    assert '![#8px #8px](https://img.example.com/1.png)' in call['content'] and len(env.hosting.uploads) == 1


async def test_failed_upload_keeps_text_and_other_images(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    env.hosting.fail = True
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': '图表'}},
                                      {'type': 'image', 'data': {'file': _b64(tiny_png())}}])
    assert entry['status'] == 'sent' and env.sender.sent[0]['content'] == '图表\n\n（图片上传失败）'


async def test_dead_ref_is_dropped_and_retried_then_active(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    pool = env.m('outbound.pool')
    now = time.time()
    pool.register(target.key, 'DEAD', APPID, now=now)
    pool.register(target.key, 'GOOD', APPID, now=now + 1)
    env.sender.fail_codes = [40034005]
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': 'hello'}}])
    assert entry['status'] == 'sent' and [c.get('msg_id') for c in env.sender.sent] == ['DEAD', 'GOOD']
    assert env.sender.sent[1]['msg_type'] == 0
    pool.clear()
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': 'again'}}])
    assert entry['route'] == '主动' and 'msg_id' not in env.sender.sent[-1]
    stats = env.m('store').active_stats()
    assert stats[0]['target'] == 'group:123456789' and stats[0]['ok'] == 1


async def test_send_failure_other_code_is_recorded(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    env.sender.fail_codes = [40034100]
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': 'hello'}}])
    assert entry['status'] == 'failed' and '40034100' in entry['route']
    assert env.m('store').active_stats()[0]['fail'] == 1


def _received(env, chat, *, appid=APPID, ref='REFIDX_1') -> int:
    """登记一条收到的消息,返回 PB 引用它时 reply 段里的 ID。"""
    return env.m('onebot.msgcache').put({'message': []}, official_id='TRIGGER', appid=appid, chat=chat, ref=ref)


def _reply(mid, text='结果') -> list:
    return [{'type': 'reply', 'data': {'id': str(mid)}}, {'type': 'text', 'data': {'text': text}}]


async def test_pb_quote_becomes_official_quote(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    pool = env.m('outbound.pool')
    pool.register(target.key, 'OLDER', APPID, now=time.time() - 60)
    pool.register(target.key, 'TRIGGER', APPID)
    mid = _received(env, target.key)
    entry = await ob.process(target, _reply(mid))
    image = await ob.process(target, _reply(mid, '图') + [{'type': 'image', 'data': {'file': _b64(tiny_png())}}])
    plain = await ob.process(target, [{'type': 'text', 'data': {'text': '没有引用'}}])
    assert [(c['msg_type'], c.get('message_reference_id'), c['msg_id']) for c in env.sender.sent] == [
        (0, 'REFIDX_1', 'TRIGGER'), (2, 'REFIDX_1', 'TRIGGER'), (0, None, 'OLDER')], '引用时优先用被引用消息自己的凭证'
    assert (entry['quote'], image['quote'], plain['quote']) == (True, True, False) and entry['content'] == '结果'


async def test_private_quote(env, ob):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    bind_user(env)
    target, _reason = ob.resolve_user(APPID, 10001)
    await ob.process(target, _reply(_received(env, 'u:USEROPENID000001')))
    assert env.sender.sent[0]['scope'] == 'private' and env.sender.sent[0]['message_reference_id'] == 'REFIDX_1'


@pytest.mark.parametrize('make', [
    lambda env, key: 123456, lambda env, key: 'x', lambda env, key: None,       # 缓存里没有、不是数字
    lambda env, key: _received(env, key, ref=''),                               # 平台没有给引用标识
    lambda env, key: _received(env, 'g:OTHERGROUP'),                            # 别的会话
    lambda env, key: _received(env, key, appid=OTHER_APPID),                    # 别的机器人
])
async def test_message_is_sent_without_unusable_quote(env, ob, target, make):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    entry = await ob.process(target, _reply(make(env, target.key)))
    assert entry['status'] == 'sent' and not entry['quote'] and 'message_reference_id' not in env.sender.sent[0]


async def test_records_from_before_the_upgrade_are_not_quoted(env, ob, target):
    mid = _received(env, target.key)
    rec = env.m('state').persistent().msgcache.items[mid]
    del rec['_ref'], rec['_chat']
    assert ob.quote_of(target, _reply(mid)) is None


async def test_notices_in_place_of_a_reply_keep_its_quote(env, ob, target):
    set_config(env, dry_run=False)
    mid = _received(env, target.key)
    env.llm.responder = reject_reply('ads')
    await ob.process(target, _reply(mid, '加群领福利'))
    env.llm.responder = lambda *a: 'garbage'
    await ob.process(target, _reply(mid, '审核不可用'))
    await ob.process(target, _reply(mid) + [{'type': 'record', 'data': {'file': 'base64://AAAA'}}])
    prompts = env.m('prompts')
    assert [(c['content'], c['message_reference_id']) for c in env.sender.sent] == [
        (text, 'REFIDX_1') for text in (prompts.block_notice('ads'), prompts.AUDIT_UNAVAILABLE, prompts.MEDIA_UNSUPPORTED)]


async def test_dry_run_records_the_quote(env, ob, target):
    env.llm.responder = pass_reply
    entry = await ob.process(target, _reply(_received(env, target.key)))
    assert entry['status'] == 'dry_run' and entry['quote'] is True


async def test_refused_quote_is_dropped_but_message_is_sent(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply
    env.sender.fail_codes = [40034138]
    entry = await ob.process(target, _reply(_received(env, target.key)))
    assert ['message_reference_id' in c for c in env.sender.sent] == [True, False]
    assert entry['status'] == 'sent' and not entry['quote'] and '未附带引用（错误码 40034138）' in entry['route']


BUTTONS = [[{'text': '按钮', 'data': '/x ', 'type': 2}]]


async def test_quote_and_button_together(env, ob, target):
    set_config(env, dry_run=False)
    quote = ob.Quote('REFIDX_1', 'TRIGGER')
    env.sender.fail_codes = [None, 304037]
    entries = [await ob.send_notice(target, '提示', buttons=BUTTONS, quote=quote) for _ in range(3)]
    assert [('message_reference_id' in c, 'buttons' in c) for c in env.sender.sent] == [
        (True, True), (True, True), (False, False), (True, False)], '没有按钮权限之后仍然引用'
    assert [(e['quote'], e['buttons']) for e in entries] == [(True, ['按钮']), (False, []), (True, [])]
    assert '未附带引用与按钮（错误码 304037）' in entries[1]['route']


@pytest.mark.parametrize('code', [304037, {'code': 11255, 'err_code': 40034029}, 40034105])
async def test_refused_button_is_dropped_but_message_is_sent(env, ob, target, code):
    set_config(env, dry_run=False)
    env.sender.fail_codes = [code]
    entry = await ob.send_notice(target, '提示', buttons=BUTTONS)
    first, second = env.sender.sent
    assert first['buttons'] == BUTTONS and first['msg_type'] == 2, '按钮只能挂在 Markdown 消息下面'
    assert 'buttons' not in second and second['msg_type'] == 0 and second['content'] == '提示'
    assert entry['status'] == 'sent' and '未附带按钮' in entry['route'] and entry['buttons'] == []


async def test_missing_button_permission_is_remembered(env, ob, target, monkeypatch):
    set_config(env, dry_run=False)
    env.sender.fail_codes = [304037]
    await ob.send_notice(target, '提示', buttons=BUTTONS)
    env.sender.sent.clear()
    entry = await ob.send_notice(target, '提示', buttons=BUTTONS)
    assert len(env.sender.sent) == 1 and 'buttons' not in env.sender.sent[0] and '没有按钮权限' in entry['route']
    monkeypatch.setattr(ob, '_BUTTON_RETRY_AFTER', -1)
    env.m('state').persistent().no_buttons.clear()
    env.sender.fail_codes = [304037]
    await ob.send_notice(target, '提示', buttons=BUTTONS)
    await ob.send_notice(target, '提示', buttons=BUTTONS)
    assert 'buttons' in env.sender.sent[-1], '过了一段时间再试'


@pytest.mark.parametrize('code', [40034006, 40034100, 40054005, 40054007, 50055001, -1, {'message': 'timeout'}])
async def test_failures_unrelated_to_button_are_not_resent(env, ob, target, code):
    set_config(env, dry_run=False)
    env.sender.fail_codes = [code]
    entry = await ob.send_notice(target, '提示', buttons=BUTTONS)
    assert entry['status'] == 'failed' and len(env.sender.sent) == 1


async def test_dead_ref_drops_button_for_later_attempts(env, ob, target):
    set_config(env, dry_run=False)
    pool = env.m('outbound.pool')
    for i in range(3):
        pool.register(target.key, f'M{i}', APPID, now=time.time() + i)
    env.sender.fail_codes = [40034024]
    entry = await ob.send_notice(target, '提示', buttons=BUTTONS)
    assert entry['status'] == 'sent' and [(c['msg_id'], 'buttons' in c) for c in env.sender.sent] == [('M0', True), ('M1', False)]


async def test_err_code_takes_precedence(env, ob, target):
    set_config(env, dry_run=False)
    env.m('outbound.pool').register(target.key, 'DEAD', APPID)
    env.sender.fail_codes = [{'code': 11255, 'err_code': 40034024}]
    entry = await ob.send_notice(target, '提示')
    assert entry['status'] == 'sent' and entry['route'] == '主动', '凭证失效按 err_code 判断'


async def test_framework_error_template_is_kept_out_of_own_sends(env, ob, target):
    set_config(env, dry_run=False)
    env.m('framework').handle_send_failures()
    env.sender.fail_codes = [304037, 40034100]
    entry = await ob.send_notice(target, '提示', buttons=BUTTONS)
    assert entry['status'] == 'failed' and len(env.sender.sent) == 2 and env.sender.error_templates == 0
    env.sender.fail_codes = [40034100]
    await env.sender.send_to_group(GID, '其他插件的消息')
    assert env.sender.error_templates == 1, '不影响其他插件的发送'


async def test_block_archives_and_sends_category_notice(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = reject_reply('ads')
    env.m('onebot.actions').note_trigger(target.key, {'user_openid': 'USEROPENID000001', 'user_qq': '10001', 'command': '#pb run x'})
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': '加群领福利'}},
                                      {'type': 'image', 'data': {'file': _b64(tiny_png())}}],
                             ctx=env.m('onebot.actions')._trigger(target.key))
    assert entry['status'] == 'blocked' and env.hosting.uploads == [], '没通过审核的图片不上传图床'
    assert env.sender.sent[0]['content'] == env.m('prompts').block_notice('ads')
    total, rows = env.m('store').archive_query()
    assert total == 1 and rows[0]['category'] == 'ads' and rows[0]['user_qq'] == '10001' and rows[0]['command'] == '#pb run x'
    assert os.path.isfile(os.path.join(env.m('paths').DATA_DIR, 'archive', rows[0]['images'][0]))


async def test_unavailable_sends_notice_every_time(env, ob, target):
    set_config(env, dry_run=False)
    env.llm.responder = lambda *a: 'garbage'
    for _ in range(2):
        await ob.process(target, [{'type': 'text', 'data': {'text': 'hello'}}])
    assert [c['content'] for c in env.sender.sent] == [env.m('prompts').AUDIT_UNAVAILABLE] * 2


async def test_fixed_prompt_text_from_pb_is_whitelisted(env, ob, target):
    set_config(env, dry_run=False)
    entry = await ob.process(target, [{'type': 'text', 'data': {'text': env.m('prompts').PB_OFFLINE}}])
    assert entry['status'] == 'sent' and env.llm.calls == []


async def test_resolve_targets(env, ob):
    serve_group(env, 'GROUPOPENID0002', '22222222', proactive=False)
    t, reason = await ob.resolve_group(APPID, '22222222')
    assert t is None and reason == env.m('prompts').REFUSE_NO_PROACTIVE
    t, reason = await ob.resolve_group(APPID, '99999999')
    assert t is None and reason == '群号未绑定'
    bind_user(env, 'USEROPENID000002', '10002')
    t, _ = ob.resolve_user(APPID, '10002')
    assert (t.scope, t.openid) == ('private', 'USEROPENID000002')
    assert ob.resolve_user(APPID, '10003')[0] is None


async def test_local_file_images_from_local_file_service(env, ob, target, tmp_path):
    png = tiny_png()
    path = tmp_path / 'mcl' / 'data' / 'top.mrxiaom.overflow-local-file-service' / 'u.png'
    path.parent.mkdir(parents=True)
    path.write_bytes(png)
    out = await ob.compose(target, [{'type': 'image', 'data': {'file': 'file:///' + str(path).lstrip('/')}}])
    assert out.kind == 'markdown' and len(out.images) == 1


async def test_image_failure_reason_goes_to_log_and_outbox(env, ob, target, tmp_path, caplog):
    entry = await ob.process(target, [{'type': 'image', 'data': {'file': 'file:///' + str(tmp_path / 'x.png').lstrip('/')}}])
    assert entry['content'] == env.m('prompts').IMAGE_FAILED and entry['origin'] == 'plugin'
    assert '不在允许读取的目录' in entry['note'] and 'file:///' in entry['note']
    assert any('不在允许读取的目录' in r.getMessage() for r in caplog.records)
