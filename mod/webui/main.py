"""Web 面板入口:注册「PB 框架桥接」侧边栏页面与 /api/ext/pb-elainabot/ 下的数据路由。

页面是一份静态外壳(templates/ 下各标签的 HTML / JS 在注册时拼好),各标签打开时再 fetch 对应的 JSON 路由取数据。
路由注册为需要登录(auth=True,框架用会话 cookie 鉴权);页面要在 on_unload 里注销,路由框架会按插件清理,
这里也逐条注销,保持对称。
"""

from __future__ import annotations

import asyncio
import json
import os

from aiohttp import web

from core.plugin import web_pages

from .. import config, framework, state
from .pages import bindings, overview, records, settings, update

PAGE_KEY = 'pb_elainabot'
ROUTE = '/api/ext/pb-elainabot'
_TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')
_TABS = ('overview', 'bindings', 'outbox', 'archive', 'stats', 'config', 'update')
_ICON = ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" '
         'stroke-linecap="round" stroke-linejoin="round"><path d="M8 9l-4 3 4 3"/><path d="M16 9l4 3-4 3"/>'
         '<path d="M13.5 5l-3 14"/></svg>')


def _load(rel: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, rel), encoding='utf-8') as f:
        return f.read()


def render() -> str:
    html = _load('main/main.html')
    html = html.replace('__MAIN_CSS__', _load('main/main.css'))
    html = html.replace('__ICON__', _ICON)
    html = html.replace('__ROUTE__', ROUTE)
    for tab in _TABS:
        html = html.replace(f'__{tab.upper()}_HTML__', _load(f'{tab}/{tab}.html'))
    scripts = [_load('main/main.js')] + [_load(f'{tab}/{tab}.js') for tab in _TABS]
    return html.replace('__SCRIPTS__', '\n'.join(scripts))


def _json(data, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        return {}
    return body if isinstance(body, dict) else {}


def _wrap(fn, *, thread: bool = False):
    async def handler(request: web.Request) -> web.Response:
        try:
            query = dict(request.query) if request is not None and hasattr(request, 'query') else {}
            if thread:
                result = await asyncio.to_thread(fn, query)
            else:
                result = fn(query)
                if asyncio.iscoroutine(result):
                    result = await result
            return _json(result)
        except Exception as e:
            framework.log.warning(f'[面板] 生成数据出错: {type(e).__name__}: {e}')
            return _json({'error': f'{type(e).__name__}: {e}'}, 500)
    return handler


async def _post_bindings(request: web.Request) -> web.Response:
    return _json(await bindings.action(await _body(request)))


async def _save_config(request: web.Request) -> web.Response:
    values = (await _body(request)).get('values')
    if not isinstance(values, dict):
        return _json({'ok': False, 'errors': {'_': '缺少 values'}}, 400)
    old = config.get()
    ok, errors, new = config.save(values)
    if not ok:
        return _json({'ok': False, 'errors': errors})
    from .. import lifecycle     # lifecycle 顶层 import 了本模块,函数内导入避免环
    await lifecycle.apply_config(old, new)
    return _json({'ok': True, 'values': new})


async def _update_op(request: web.Request) -> web.Response:
    fn = update.OPS.get(str((await _body(request)).get('op') or ''))
    if fn is None:
        return _json({'ok': False, 'message': '未知操作'}, 400)
    return _json(await asyncio.to_thread(fn))


ROUTES = (
    ('GET', '/overview', _wrap(overview.data)),
    ('GET', '/bindings', _wrap(bindings.data)),
    ('POST', '/bindings', _post_bindings),
    ('GET', '/outbox', _wrap(records.outbox)),
    ('GET', '/archive', _wrap(records.archive)),
    ('GET', '/archive/detail', _wrap(records.archive_detail)),
    ('GET', '/stats', _wrap(records.stats)),
    ('GET', '/config', _wrap(settings.data)),
    ('POST', '/config', _save_config),
    ('GET', '/update', _wrap(lambda q: update.data(), thread=True)),
    ('POST', '/update', _update_op),
)


def register() -> None:
    web_pages.register_page(PAGE_KEY, 'PB 框架桥接', source='plugin', source_name=state.PLUGIN_NAME,
                            html=render(), icon=_ICON)
    for method, path, fn in ROUTES:
        web_pages.register_route(method, ROUTE + path, fn)


def unregister() -> None:
    web_pages.unregister_page(PAGE_KEY)
    for method, path, _fn in ROUTES:
        try:
            web_pages.unregister_route(method, ROUTE + path)
        except Exception:
            pass
