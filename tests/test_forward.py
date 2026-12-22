"""合并转发转长图:折行与分页、图上内容与送审内容一致、审核先于绘制与上传、发送与失败处理。"""

import base64
import io
import os

import pytest
from PIL import Image, ImageFont

from conftest import APPID, bind_user, pass_reply, reject_reply, serve_group, set_config, tiny_png

GID = 'GROUPOPENID0001'


def _png(size, color=(200, 30, 30)) -> bytes:
    return tiny_png(color, size)


def _text(t):
    return {'type': 'text', 'data': {'text': t}}


def _image(data):
    return {'type': 'image', 'data': {'file': 'base64://' + base64.b64encode(data).decode()}}


def _node(*segs, name='输出内容'):
    return {'type': 'node', 'data': {'uin': 1, 'user_id': 1, 'name': name, 'nickname': name, 'content': list(segs)}}


def _forward(*nodes, source='运行结果'):
    return {'messages': list(nodes), 'source': source, 'summary': '摘要不显示', 'news': [{'text': '预览不显示'}]}


@pytest.fixture
def longimg(env):
    return env.m('outbound.longimg')


@pytest.fixture
def fwd(env):
    return env.m('outbound.forward')


@pytest.fixture
def ob(env):
    return env.m('outbound.pipeline')


@pytest.fixture
def target(env, ob):
    serve_group(env)
    return ob.Target(APPID, 'group', GID, '123456789', '测试群')


@pytest.fixture
def live(env):
    """真实发送,审核一律通过。"""
    set_config(env, dry_run=False)
    env.llm.responder = pass_reply


def _album(longimg, entries, **kw):
    album = longimg.Album(longimg.load_fonts(), **kw)
    for parts in entries:
        album.add('', parts)
    return album


# ──────── 文字整理与折行 ────────────────────────────────────────────────

def test_clean_removes_what_cannot_be_seen(longimg):
    assert longimg.clean('a\u202eb\u200bc\x07\r\n\td') == 'abc\n    d'
    assert longimg.clean('\n  \n  缩进保留\n\n末尾\n \n') == '  缩进保留\n\n末尾'
    assert longimg.clean('x\u200dy\ufe0f') == 'xy' and longimg.clean('👨\u200d👩 ❤\ufe0f') == '👨\u200d👩 ❤\ufe0f'
    assert longimg.clean(' \n\u3000\n') == ''


def test_wrap_keeps_text_and_width(longimg):
    fonts = longimg.load_fonts()
    text = ('The quick brown fox jumps over the lazy dog, again and again. ' * 6 + '\n'
            + '\n' + 'https://example.com/' + 'a' * 300 + '\n' + '短行')
    lines = list(fonts.wrap(text, longimg.INNER, longimg.TEXT))
    assert ''.join(t + ('\n' if last else '') for t, last in lines) == text + '\n', '折行不增减任何字符'
    assert len(lines) > 6 and sum(last for _, last in lines) == 4
    for line, _last in lines:
        width = sum(fonts.width(u, c, longimg.TEXT) for u, c in fonts.units(line.rstrip(',. ')))
        assert width <= longimg.INNER
    assert all(not line.startswith((',', '.')) for line, _ in lines), '标点不放在行首'
    first = lines[0][0]
    assert first.endswith(' ') and not lines[1][0].startswith(' '), '英文在空格后断开'


def test_wrap_limits_characters_without_width(longimg):
    lines = list(longimg.load_fonts().wrap('e' + '\u0301' * 1000, longimg.INNER, longimg.TEXT))
    assert len(lines) >= 5 and max(len(t) for t, _ in lines) <= 200


# ──────── 分页 ──────────────────────────────────────────────────────────

def test_entries_stay_whole_and_captions_stay_with_images(env, longimg):
    pic = env.m('outbound.media').prepare(_png((longimg.INNER, 1500)))
    album = _album(longimg, [['caption', pic]] * 5, page_height=4000)
    pages, cut = album.paginate()
    assert not cut and [len(p.cards) for p in pages] == [2, 2, 1]
    for page in pages:
        assert page.height <= 4000
        for card in page.cards:
            assert card.begins and [type(i).__name__ for _, i in card.items] == ['Line', 'Picture']
            assert card.items[1][1].drawn == 1500


def test_caption_moves_to_next_page_with_its_image(env, longimg):
    pic = env.m('outbound.media').prepare(_png((longimg.INNER, 1500)))
    album = _album(longimg, [['a', pic, 'b', pic, 'c', pic]], page_height=4000)
    pages, _ = album.paginate()
    assert len(pages) == 2
    for page in pages:
        kinds = [type(i).__name__ for card in page.cards for _, i in card.items]
        assert kinds == ['Line', 'Picture'] * (len(kinds) // 2), '标题与它后面的图片在同一张上'


def test_long_text_is_split_evenly_without_losing_lines(longimg):
    text = '\n'.join(f'line {i}' for i in range(200))
    album = _album(longimg, [[text]], page_height=4000)
    pages, cut = album.paginate()
    heights = [p.height for p in pages]
    assert not cut and len(pages) == 3 and max(heights) <= 4000 and max(heights) - min(heights) < 200
    assert [card.begins for p in pages for card in p.cards] == [True, False, False]
    assert ''.join(album.kept(pages)) == text + '\n'


def test_page_limit_cuts_the_rest(longimg):
    lines = [f'line {i}' for i in range(500)]
    album = longimg.Album(longimg.load_fonts(), page_height=2000, most=2)
    assert album.add('', ['\n'.join(lines)]) is False, '已经放不下更多内容'
    pages, cut = album.paginate()
    kept = ''.join(album.kept(pages)).splitlines()
    assert cut and len(pages) == 2 and max(p.height for p in pages) <= 2000
    assert 50 < len(kept) < 80 and kept == lines[:len(kept)]


def test_image_never_overflows_a_page(env, longimg):
    media = env.m('outbound.media')
    tall = media.prepare(_png((100, 9000)))
    half = media.prepare(_png((longimg.INNER, 1500)))
    album = _album(longimg, [['text'], ['标题', tall], [half, 'x\n' * 60]], page_height=3000, title='Title')
    pages, cut = album.paginate()
    assert not cut and max(p.height for p in pages) <= 3000
    pictures = [i for p in pages for c in p.cards for _, i in c.items if isinstance(i, longimg.Picture)]
    assert [p.crop for p in pictures] == [9000, 1500], '太高的图片等比缩小,不切开'
    assert pictures[0].drawn < 3000 and pictures[0].width == max(1, round(100 * pictures[0].drawn / 9000))


def test_long_entry_starts_on_a_new_page_when_its_first_image_does_not_fit(env, longimg):
    pic = env.m('outbound.media').prepare(_png((longimg.INNER, 3000)))
    album = _album(longimg, [['\n'.join('x' * 25)], [pic, '\n'.join('y' * 60)]], page_height=4000)
    pages, cut = album.paginate()
    assert not cut and max(p.height for p in pages) <= 4000
    assert len(pages[0].cards) == 1 and isinstance(pages[1].cards[0].items[0][1], longimg.Picture)


# ──────── 绘制 ──────────────────────────────────────────────────────────

def _pixels(longimg, album):
    pages, _ = album.paginate()
    return [Image.open(io.BytesIO(img.data)).convert('RGB') for img in album.render(pages)]


def _near(a, b, tolerance=6):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def test_render_places_card_text_and_image(env, longimg):
    pic = env.m('outbound.media').prepare(_png((200, 100), (0, 128, 0)))
    page = _pixels(longimg, _album(longimg, [['HHHH'], [pic]]))[0]
    left = longimg.MARGIN + longimg.PAD
    assert page.width == longimg.WIDTH and _near(page.getpixel((4, 4)), (0xEC, 0xEE, 0xF1))
    assert _near(page.getpixel((left + 600, longimg.MARGIN + 60)), (255, 255, 255))
    row = page.crop((left, longimg.MARGIN + longimg.PAD, left + 200, longimg.MARGIN + longimg.PAD + longimg.TEXT_LINE))
    assert row.convert('L').getextrema()[0] < 60, '文字画在第一张卡片里'
    second = longimg.MARGIN + 2 * longimg.PAD + longimg.TEXT_LINE + longimg.GAP + longimg.PAD + longimg.IMAGE_GAP
    assert _near(page.getpixel((left + 200, second + 100)), (0, 128, 0)), '小图放大到两倍'
    assert _near(page.getpixel((left + 420, second + 100)), (255, 255, 255))


def test_render_trims_blank_bottom_of_images(env, longimg):
    canvas = Image.new('RGB', (400, 800), 'white')
    canvas.paste((0, 0, 255), (0, 0, 400, 100))
    out = io.BytesIO()
    canvas.save(out, 'PNG')
    album = _album(longimg, [[env.m('outbound.media').prepare(out.getvalue())]])
    pages, _ = album.paginate()
    assert pages[0].cards[0].items[0][1].crop == 100 + longimg.PAD


def test_encode_uses_jpeg_for_photos_only(longimg):
    photo = Image.frombytes('RGB', (300, 300), os.urandom(300 * 300 * 3))
    assert longimg.encode(photo).mime == 'image/jpeg'
    assert longimg.encode(Image.new('RGB', (300, 300), 'white')).mime == 'image/png'


def test_find_fonts_needs_a_font_with_chinese(longimg, tmp_path):
    data = ImageFont.load_default(20).font_bytes
    (tmp_path / 'wqy-latin-only.ttf').write_bytes(data)
    (tmp_path / 'broken.ttf').write_bytes(b'not a font')
    assert longimg.find_fonts([str(tmp_path), str(tmp_path / 'missing')]) is None


def test_system_fonts_draw_chinese_and_emoji(longimg):
    fonts = longimg.find_fonts()
    if fonts is None:
        pytest.skip('系统里没有中文字体')
    assert fonts.name and fonts.main.has('这') and not fonts.main.has('\U0010fffe')
    lines = list(fonts.wrap('中文，' * 40, longimg.INNER, longimg.TEXT))
    assert len(lines) > 1 and not any(t.startswith('，') for t, _ in lines)
    if fonts.emoji is not None:
        assert ('👨\u200d👩\u200d👧', True) in list(fonts.units('家👨\u200d👩\u200d👧'))
        canvas = Image.new('RGB', (100, 60), 'white')
        fonts.draw(canvas, 10, 30, '🔥', longimg.TEXT, longimg.INK)
        r, g, b = canvas.resize((1, 1)).getpixel((0, 0))
        assert r > b, '画出来是彩色的'


# ──────── 解析与转换 ────────────────────────────────────────────────────

async def test_convert_collects_everything_shown(env, fwd):
    bind_user(env, 'USEROPENID000001', '10001', '甲')
    params = _forward(
        _node({'type': 'at', 'data': {'qq': '10001'}}, {'type': 'at', 'data': {'qq': '99999'}}, {'type': 'at', 'data': {'qq': 'all'}},
              _text('用 #pb help\n'), _image(_png((50, 50))), _text('图后'), name='第一条'),
        _node({'type': 'face', 'data': {'id': '1'}}, name='只有表情'),
        _node(_text('来源行\n'), name='第二条'), source='自定义\n标题')
    out = await fwd.convert(APPID, params)
    assert out.total == 3 and not out.cut and len(out.images) == 1
    assert out.audit_text == '自定义 标题\n第一条\n@甲 @99999 用 /pb help\n图后\n第二条\n来源行\n'
    assert out.text('<{}>') == '自定义 标题\n第一条\n@甲 @99999 用 /pb help\n<0>图后\n第二条\n来源行\n'


async def test_convert_hides_default_title_and_repeated_names(fwd):
    out = await fwd.convert(APPID, _forward(_node(_text('甲')), _node(_text('乙')), source='输出过长，请查看聊天记录'))
    assert out.audit_text == '甲\n乙\n'
    assert await fwd.convert(APPID, _forward(_node({'type': 'face', 'data': {}}), _node(_text(' \n')))) is None


async def test_convert_replaces_unsupported_content_with_notes(env, fwd):
    prompts = env.m('prompts')
    frames = [Image.new('RGB', (8, 8), (90 * i, 0, 0)) for i in range(3)]
    gif = io.BytesIO()
    frames[0].save(gif, 'GIF', save_all=True, append_images=frames[1:])
    out = await fwd.convert(APPID, _forward(
        _node({'type': 'record', 'data': {}}), _node({'type': 'video', 'data': {}}), _node(_image(gif.getvalue())),
        _node({'type': 'image', 'data': {'file': 'file:///etc/passwd'}}), _node(_text('来自：甲(10001)\n【消息内容】\n'))))
    notes = [x.text for x in out.kept if hasattr(x, 'text')]
    assert notes == [prompts.NOTE_RECORD, prompts.NOTE_VIDEO, prompts.NOTE_ANIMATED, prompts.NOTE_IMAGE_FAILED, prompts.NOTE_NESTED]
    assert out.audit_text == '来自：甲(10001)\n【消息内容】\n', '固定说明不送审'
    assert [i.mime for i in out.images] == ['image/png'] and len(out.problems) == 1 and '/etc/passwd' in out.problems[0]


@pytest.mark.parametrize('name, limit', [('_MAX_IMAGES', 3), ('_MAX_PIXELS', 1200), ('_MAX_BYTES', 1)])
async def test_convert_stops_at_image_limits(env, fwd, monkeypatch, name, limit):
    monkeypatch.setattr(fwd, name, limit)
    nodes = [_node(_text(f'第{i}条'), _image(_png((20, 20), (i, 0, 0)))) for i in range(5)]
    out = await fwd.convert(APPID, _forward(*nodes))
    assert out.cut and len(out.images) == (1 if name == '_MAX_BYTES' else 3) and '第4条' not in out.audit_text


async def test_convert_stops_parsing_hopelessly_long_input(env, fwd, monkeypatch):
    monkeypatch.setattr(fwd, '_MAX_TEXT', 100)
    out = await fwd.convert(APPID, _forward(*[_node(_text(f'{i}' * 60)) for i in range(5)]))
    assert out.cut and out.total == 5 and '1' * 60 in out.audit_text and '2' * 60 not in out.audit_text


# ──────── 审核与发送 ────────────────────────────────────────────────────

async def test_forward_is_audited_then_drawn_and_sent_as_one_markdown(env, ob, target, live):
    env.m('outbound.pool').register(target.key, 'MSG1', APPID)
    original = _png((60, 40))
    seen = []

    def responder(system, text, images):
        seen.append((text, images, list(env.hosting.uploads)))
        return pass_reply(system, text, images)
    env.llm.responder = responder
    entry = await ob.process_forward(target, _forward(_node(_text('第一条')), _node(_text('第二条'), _image(original)),
                                                      _node(_text('第三条')), source='我的标题'), int_id=5)
    assert entry['status'] == 'sent' and entry['kind'] == 'forward' and entry['route'] == '被动' and '3 条' in entry['note']
    text, images, uploads = seen[0]
    assert len(seen) == 1 and uploads == [], '先审核再上传'
    assert all(t in text for t in ('我的标题', '第一条', '第二条', '第三条')) and '预览不显示' not in text
    assert images == ['data:image/png;base64,' + base64.b64encode(original).decode()], '送审的是原图'
    call, = env.sender.sent
    assert call['msg_type'] == 2 and call['msg_id'] == 'MSG1' and len(env.hosting.uploads) == 1
    head, footer = call['content'].split('\n\n')
    assert head.startswith('![#1200px #') and footer == '> 本条消息由转发消息转换，共 3 条'


async def test_single_image_is_sent_as_is(env, ob, target, live):
    original = _png((60, 40))
    await ob.process_forward(target, _forward(_node(_image(original))))
    assert env.hosting.uploads[0]['size'] == len(original)
    assert env.sender.sent[0]['content'] == '![#60px #40px](https://img.example.com/1.png)\n\n> 本条消息由转发消息转换'
    await ob.process_forward(target, _forward(_node(_image(original)), source='成绩单 #pb info'))
    assert env.sender.sent[1]['content'].startswith('成绩单 /pb info\n\n![#60px') and '成绩单' in env.llm.calls[-1]['text']


async def test_single_entry_uses_its_own_height_limit(env, ob, target, live):
    set_config(env, forward_single_height=9000, forward_page_height=2000)
    lines = '\n'.join(f'line {i}' for i in range(100))
    await ob.process_forward(target, _forward(_node(_text(lines))))
    await ob.process_forward(target, _forward(_node(_text(lines)), _node(_text('end'))))
    assert [c['content'].count('![#1200px') for c in env.sender.sent] == [1, 3]


async def test_blocked_forward_is_archived_and_never_uploaded(env, ob, target, live):
    env.llm.responder = reject_reply('ads')
    entry = await ob.process_forward(target, _forward(_node(_text('加群领福利'), _image(_png((30, 30)))), _node(_text('第二条'))),
                                     ctx={'command': '#pb run x', 'user_qq': '10001'})
    assert entry['status'] == 'blocked' and entry['kind'] == 'forward' and env.hosting.uploads == []
    assert [c['content'] for c in env.sender.sent] == [env.m('prompts').block_notice('ads')]
    total, rows = env.m('store').archive_query()
    assert total == 1 and rows[0]['command'] == '#pb run x' and len(rows[0]['images']) == 1
    assert rows[0]['text'] == '加群领福利\n\n[图片 30×30]\n\n第二条'


async def test_unavailable_audit_blocks_forward(env, ob, target, live):
    env.llm.responder = lambda *a: 'garbage'
    entry = await ob.process_forward(target, _forward(_node(_text('甲')), _node(_text('乙'))))
    assert entry['status'] == 'blocked' and env.hosting.uploads == []
    assert env.sender.sent[0]['content'] == env.m('prompts').AUDIT_UNAVAILABLE and env.m('store').archive_query()[0] == 0


async def test_cut_content_is_neither_audited_nor_drawn(env, ob, target, live):
    set_config(env, forward_page_height=2000, forward_max_images=1)
    lines = '\n'.join(f'row{i}!' for i in range(400))
    await ob.process_forward(target, _forward(_node(_text('head')), _node(_text(lines))))
    text = '\n'.join(c['text'] for c in env.llm.calls)
    assert 'row0!' in text and 'row20!' in text and 'row399!' not in text
    content = env.sender.sent[0]['content']
    assert content.count('![#') == 1 and content.endswith('> 本条消息由转发消息转换，共 2 条，内容过长，后面的部分未显示')


async def test_hidden_direction_marks_do_not_reach_audit_or_image(env, ob, target, live):
    await ob.process_forward(target, _forward(_node(_text('a\u202ecba\u202c')), _node(_text('b'))))
    assert '|acba' in env.llm.calls[0]['text']


async def test_length_rejection_splits_images_into_two_messages(env, ob, target, live):
    set_config(env, forward_page_height=2000)
    lines = '\n'.join(f'line {i}' for i in range(90))
    env.sender.fail_codes = [40054007]
    entry = await ob.process_forward(target, _forward(_node(_text(lines)), _node(_text('end'))))
    whole, first, second = (c['content'] for c in env.sender.sent)
    assert whole.count('![#') == 3 and first.count('![#') == 2 and second.count('![#') == 1
    assert '> 本条消息' not in first and second.endswith('共 2 条') and len(env.hosting.uploads) == 3
    assert entry['status'] == 'sent' and '分条发送' in entry['route']


async def test_other_send_failures_are_not_split(env, ob, target, live):
    set_config(env, forward_page_height=2000)
    env.sender.fail_codes = [40034100]
    entry = await ob.process_forward(target, _forward(_node(_text('line\n' * 90)), _node(_text('end'))))
    assert entry['status'] == 'failed' and '40034100' in entry['route'] and len(env.sender.sent) == 1


async def test_missing_font_sends_fixed_notice_without_audit(env, ob, target, live, longimg, monkeypatch):
    monkeypatch.setattr(longimg, '_fonts', None)
    monkeypatch.setattr(longimg, 'find_fonts', lambda: None)
    entry = await ob.process_forward(target, _forward(_node(_text('长输出'))))
    assert env.sender.sent[0]['content'] == env.m('prompts').FORWARD_FAILED and env.llm.calls == []
    assert '中文字体' in entry['note'] and entry['kind'] == 'notice'


async def test_render_failure_sends_fixed_notice(env, ob, target, live, longimg, monkeypatch):
    monkeypatch.setattr(longimg, 'encode', lambda img: 1 / 0)
    entry = await ob.process_forward(target, _forward(_node(_text('长输出'))))
    assert env.sender.sent[0]['content'] == env.m('prompts').FORWARD_FAILED and env.hosting.uploads == []
    assert 'ZeroDivisionError' in entry['note']


async def test_dry_run_never_uploads_or_sends(env, ob, target):
    env.llm.responder = pass_reply
    entry = await ob.process_forward(target, _forward(_node(_text('甲')), _node(_text('乙'))))
    assert entry['status'] == 'dry_run' and entry['content'].startswith('[图片 1200×') and entry['thumbs'][0]
    assert env.sender.sent == [] and env.hosting.uploads == []
