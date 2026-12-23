"""Web 面板:页面拼装与各数据路由。"""

import json
import os

import pytest

from conftest import APPID, bind_user, serve_group


class Req:
    def __init__(self, query=None, body=None):
        self.query = query or {}
        self._body = body or {}

    async def json(self):
        return self._body


@pytest.fixture
def webui(env):
    from core.plugin import web_pages
    ui = env.m('webui.main')
    ui.register()
    yield ui, web_pages
    ui.unregister()


async def _get(web_pages, ui, path, query=None):
    entry = web_pages.match_route('GET', ui.ROUTE + path)
    resp = await entry['handler'](Req(query))
    return json.loads(resp.text)


async def _post(web_pages, ui, path, body):
    entry = web_pages.match_route('POST', ui.ROUTE + path)
    resp = await entry['handler'](Req(body=body))
    return json.loads(resp.text)


async def test_page_contains_all_tabs(env, webui):
    ui, web_pages = webui
    html = web_pages.get_page_html(ui.PAGE_KEY)
    for tab in ('overview', 'bindings', 'outbox', 'archive', 'stats', 'config', 'update'):
        assert f'data-tab="{tab}"' in html and f'TABS.{tab} = ' in html
    assert '__' + 'SCRIPTS__' not in html and ui.ROUTE in html


async def test_overview_and_config(env, webui):
    ui, web_pages = webui
    serve_group(env)
    data = await _get(web_pages, ui, '/overview')
    assert data['dry_run'] is True and data['bots'][0]['appid'] == APPID and data['bots'][0]['connected'] is False
    assert data['audit']['prompt_ok'] is True and data['fonts'] == {'name': '测试字体', 'emoji': False}
    cfg = await _get(web_pages, ui, '/config')
    assert cfg['groups'][0]['whitelisted'] is True and cfg['groups'][0]['group_no'] == '123456789'
    assert cfg['providers'][0]['models'] == ['fake-vision']
    assert cfg['overflow_connections'][0]['host'].endswith(f'/onebot/{APPID}')
    r = await _post(web_pages, ui, '/config', {'values': {'pb_prefix': '!!'}})
    assert r['ok'] and env.m('config').get()['pb_prefix'] == '!!'
    r = await _post(web_pages, ui, '/config', {'values': {'onebot_port': 'abc'}})
    assert not r['ok'] and 'onebot_port' in r['errors']


async def test_overview_warns_when_no_qq_is_protected(env, webui):
    from conftest import set_config
    ui, web_pages = webui
    async def warned():
        return any('自助绑定' in w for w in (await _get(web_pages, ui, '/overview'))['warnings'])
    assert await warned()
    set_config(env, protected_qq='10001')
    assert not await warned()
    set_config(env, protected_qq='', self_bind=False)
    assert not await warned()


async def test_overview_warns_without_chinese_font(env, webui, monkeypatch):
    ui, web_pages = webui
    longimg = env.m('outbound.longimg')
    monkeypatch.setattr(longimg, '_fonts', None)
    monkeypatch.setattr(longimg, 'find_fonts', lambda: None)
    data = await _get(web_pages, ui, '/overview')
    assert data['fonts']['name'] == '' and any('中文字体' in w for w in data['warnings'])


async def test_bindings_routes(env, webui):
    ui, web_pages = webui
    env.m('store').note_unbound(APPID, 'USEROPENID000009', '新人', '')
    data = await _get(web_pages, ui, '/bindings')
    assert data['unbound'][0]['openid'] == 'USEROPENID000009' and data['appids'][0]['appid'] == APPID
    r = await _post(web_pages, ui, '/bindings', {'action': 'bind_user', 'appid': APPID, 'openid': 'USEROPENID000009', 'qq': '10009'})
    assert r['ok'] and env.m('store').user_by_qq(APPID, '10009')['nickname'] == '新人'
    assert (await _get(web_pages, ui, '/bindings'))['users'][0]['source'] == 'panel'
    r = await _post(web_pages, ui, '/bindings', {'action': 'bind_user', 'appid': 'nope', 'openid': 'x', 'qq': '10010'})
    assert not r['ok']
    r = await _post(web_pages, ui, '/bindings', {'action': 'bind_group', 'appid': APPID, 'group_openid': 'GROUPOPENID0005', 'group_no': '5555555'})
    assert r['ok'] and env.m('store').group_by_no(APPID, '5555555')
    data = await _get(web_pages, ui, '/bindings', {'q': '10009'})
    assert [u['qq'] for u in data['users']] == ['10009']


async def test_records_routes(env, webui):
    ui, web_pages = webui
    env.m('outbound.outbox').record({'status': 'dry_run', 'content': 'x', 'origin': 'pb'})
    assert (await _get(web_pages, ui, '/outbox'))['items'][0]['content'] == 'x'
    assert (await _get(web_pages, ui, '/outbox', {'status': 'sent'}))['items'] == []
    aid = env.m('store').archive_add({'appid': APPID, 'category': 'ads', 'text': '广告'})
    data = await _get(web_pages, ui, '/archive', {'keyword': '广告'})
    assert data['total'] == 1 and data['categories']['ads']['display'] == '广告引流'
    assert data['categories']['ads']['internal'] == '', '内部分类名来自当前生效的审核口径(这里是测试用的本地覆盖)'
    with open(os.path.join(env.m('paths').DATA_DIR, 'audit_prompt.md'), 'a', encoding='utf-8') as f:
        f.write('\n- ads：推广内容。说明\n')
    assert (await _get(web_pages, ui, '/archive'))['categories']['ads']['internal'] == '推广内容'
    os.remove(os.path.join(env.m('paths').DATA_DIR, 'audit_prompt.md'))
    assert (await _get(web_pages, ui, '/archive'))['categories']['ads']['internal'] == '广告引流', '没有本地覆盖时读仓库里的审核口径'
    assert (await _get(web_pages, ui, '/archive/detail', {'id': str(aid)}))['text'] == '广告'
    env.m('store').count_audit('passed', 3)
    stats = await _get(web_pages, ui, '/stats')
    assert stats['audit'][0]['n'] == 3
