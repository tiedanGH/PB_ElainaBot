"""PB 硬编码回复的模板白名单(§6.1)。

清单随仓库提供在 ``mod/audit/whitelist_templates.json``,生产环境靠 git 拉取更新:``tools/extract_pb_templates.py``
从 PB 源码提取草稿,审阅后由 ``tools/build_whitelist.py`` 转成这个文件。文件在载入后被改动过,下一次比对时就重新
载入 —— 框架只在 .py 变化时热重载插件,只更新了清单的拉取不会触发重载。文件不存在、为空或读取失败时没有任何模板,
PB 的回复整条送审 —— 只会多审、不会漏审。

一条 PB 回复必须**整条**匹配某个模板才算命中:固定文字逐字一致,占位符按类型处理 ——
  · 免审类(数字、QQ 号、时间、指令前缀、管理员配置、PB 自己生成的固定文字):运行时必须通过严格的格式校验,
    任何一个校验不过就视为没有命中,整条送审
  · 送审类(用户自定义内容、异常信息):只把这些值本身送审
模板的固定文字在载入时按发送时同样的规则转换(指令提示改写、@ 标记全角替换),比对的是转换后的文字。

文件格式(src 是 PB 源码位置,只供查阅)::

    {"version": 1, "templates": [
      {"id": "T0001", "src": "command/X.kt:10", "segments": [{"text": "项目「"}, {"ph": "user"}, {"text": "」已删除"}]},
      {"id": "T0002", "src": "command/X.kt:20", "segments": [{"text": "备份时间："}, {"ph": "fixed", "pattern": "\\\\d{4}-\\\\d{2}-\\\\d{2} \\\\d{2}:\\\\d{2}:\\\\d{2}"}]}
    ]}
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from .. import framework

TEMPLATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'whitelist_templates.json')

EXEMPT_VALIDATORS: dict[str, re.Pattern] = {
    'number': re.compile(r'^[+-]?\d{1,18}(?:\.\d{1,10})?$'),
    'qq': re.compile(r'^[1-9]\d{4,11}$'),
    'time': re.compile(r'^(?:\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?|\d{1,2}:\d{2}(?::\d{2})?)$'),
    'prefix': re.compile(r'^/$'),
}
AUDIT_KINDS = frozenset({'user', 'error'})
_MAX_TEXT = 20000


@dataclass
class Template:
    id: str
    regex: re.Pattern
    kinds: list[tuple[str, re.Pattern | None]]   # 每个占位符:(类型, 免审校验)


_templates: list[Template] | None = None
_loaded_from = ''
_loaded_stamp: tuple[int, int] | None = None
_custom_normalize = None


def _stamp(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _compile(item: dict, normalize) -> Template | None:
    pattern, kinds = ['^'], []
    for seg in item.get('segments') or []:
        if 'text' in seg:
            pattern.append(re.escape(normalize(str(seg['text']))))
            continue
        kind = str(seg.get('ph') or '')
        if kind in AUDIT_KINDS:
            kinds.append((kind, None))
        elif kind in EXEMPT_VALIDATORS:
            kinds.append((kind, EXEMPT_VALIDATORS[kind]))
        elif kind in ('fixed', 'admin') and seg.get('pattern'):
            kinds.append((kind, re.compile('^(?:' + str(seg['pattern']) + ')$')))
        else:
            return None         # 未知占位符类型:整条模板作废,宁可多审
        pattern.append('(.*?)')
    pattern.append('$')
    return Template(str(item.get('id') or ''), re.compile(''.join(pattern), re.DOTALL), kinds)


def load(path: str | None = None, normalize=None) -> list[Template]:
    """载入模板清单;normalize 为固定文字的发送前转换(默认按当前 PB 前缀做 N23、N24)。"""
    global _templates, _loaded_from, _loaded_stamp, _custom_normalize
    path = path or TEMPLATE_FILE
    custom = normalize
    if normalize is None:
        from .. import config
        from ..outbound import sanitize
        prefix = config.get()['pb_prefix']
        normalize = lambda s: sanitize.sanitize_pb_text(s, prefix)    # noqa: E731
    stamp = _stamp(path)        # 读之前取:读的过程中文件又被改了,下一次比对会再载入
    out: list[Template] = []
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        for item in (data or {}).get('templates') or []:
            try:
                t = _compile(item, normalize)
            except re.error:
                t = None
            if t is not None:
                out.append(t)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        framework.log.warning(f'[审核] 模板白名单读取失败，PB 回复将整条送审：{e}')
    _templates, _loaded_from, _loaded_stamp, _custom_normalize = out, path, stamp, custom
    return out


def templates() -> list[Template]:
    """当前生效的模板;清单文件在载入后被改动、新建或删除时,按上次的路径与转换规则重新载入。"""
    if _templates is None:
        load()
    elif _stamp(_loaded_from) != _loaded_stamp:
        load(_loaded_from, _custom_normalize)
    return _templates or []


def match(text: str, items: list[Template] | None = None) -> tuple[str, list[str]] | None:
    """整条命中某个模板时返回 (模板 ID, 需要送审的值);没有命中返回 None(整条送审)。"""
    if not text or len(text) > _MAX_TEXT:
        return None
    for t in (items if items is not None else templates()):
        m = t.regex.match(text)
        if not m:
            continue
        to_audit, ok = [], True
        for (kind, validator), value in zip(t.kinds, m.groups()):
            if validator is None:
                if value.strip():
                    to_audit.append(value)
            elif not validator.match(value):
                ok = False
                break
        if ok:
            return t.id, to_audit
    return None
