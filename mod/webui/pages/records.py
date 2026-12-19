"""「出站记录」「拦截留档」「统计」标签。"""

from __future__ import annotations

import base64
import os
import re

from ... import paths, prompts, store
from ...audit import reviewer as audit
from ...outbound import media
from ...outbound import outbox as outbox_mod

# 内部分类名写在审核口径里(mod/audit/audit_prompt.md 或本地覆盖的 data/audit_prompt.md),形如「- ads：广告引流。……」;
# 留档页从当前生效的那份读给管理员看
_NAME_RE = re.compile(r'^\s*[-*]\s*([a-z_]+)\s*[:：]\s*([^。.\n]{1,16})', re.MULTILINE)


def internal_names() -> dict:
    return {m.group(1): m.group(2).strip() for m in _NAME_RE.finditer(audit.load_prompt())}


def outbox(query: dict | None = None) -> dict:
    status = str((query or {}).get('status') or '')
    return {"items": outbox_mod.recent(200, status=status)}


def _num(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def archive(query: dict | None = None) -> dict:
    q = query or {}
    total, items = store.archive_query(
        keyword=str(q.get('keyword') or '')[:100], category=str(q.get('category') or ''),
        group=str(q.get('group') or '').strip(), user=str(q.get('user') or '').strip(),
        since=_num(q.get('since')), until=_num(q.get('until')), limit=50, offset=int(_num(q.get('offset'))))
    names = internal_names()
    cats = {k: {'display': v, 'internal': names.get(k, '')} for k, v in prompts.CATEGORIES.items()}
    return {'total': total, 'items': items, 'categories': cats}


def archive_detail(query: dict | None = None) -> dict:
    row = store.archive_get(int(_num((query or {}).get('id'))))
    if row is None:
        return {'error': '留档不存在'}
    folder = paths.data_file(paths.ARCHIVE_DIR)
    urls = []
    for name in row.get('images') or []:
        path = os.path.join(folder, os.path.basename(str(name)))
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except OSError:
            continue
        urls.append(f'data:{media.sniff(data) or "image/png"};base64,{base64.b64encode(data).decode()}')
    row['image_urls'] = urls
    return row


def stats(query: dict | None = None) -> dict:
    return {'audit': store.audit_stats(14), 'active': store.active_stats(14)}
