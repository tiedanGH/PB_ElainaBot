"""根据白名单草稿生成审阅重点清单。

用法: python -I review_whitelist.py <whitelist_draft.json> <敏感字样词表 txt> <输出 md>

词表每行一个字样，`#` 开头为分类标题；词表属于审核用的关键词，只放在 data/，不入库。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

URL_RE = re.compile(r'(?:https?|mqqapi)://[^\s{}「」（）()，。]+')


def load_words(path: Path) -> list[tuple[str, str]]:
    words, category = [], '未分类'
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith('#'):
            category = line.lstrip('#').strip()
            continue
        words.append((category, line))
    return words


def fixed_text(variant_segments: list) -> str:
    """只取模板里的固定文字（占位符的值会另外送审或校验，不在这里看）。"""
    return '\n'.join(seg[1] for seg in variant_segments if seg[0] == 'lit')


def snippet(text: str, word: str, width: int = 18) -> str:
    i = text.find(word)
    s = text[max(0, i - width):i + len(word) + width].replace('\n', ' / ')
    return s.replace('|', '\\|')


def main() -> None:
    sys.stdout.reconfigure(encoding='utf-8')
    data = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    words = load_words(Path(sys.argv[2]))
    templates, manual = data['templates'], data['manual']

    hits, urls = [], []
    for e in templates:
        texts = [fixed_text(v) for v in e['segments']]
        found = {}
        for cat, w in words:
            for t in texts:
                if w in t:
                    found.setdefault(w, (cat, snippet(t, w)))
                    break
        if found:
            hits.append((e, found))
        links = sorted({u for t in texts for u in URL_RE.findall(t)})
        if links:
            urls.append((e, links))

    traced = [e for e in templates if e.get('traced')]
    lines = [
        '# 白名单审阅重点',
        '',
        '> 配合 `whitelist_draft.md` 使用，由脚本从草稿生成；编号与草稿一致。',
        '',
        '## 一、审阅只需要看两件事',
        '',
        '模板机制本身不会放过用户内容：一条回复必须整条匹配模板，固定部分逐字一致；免审的占位值运行时要通过格式校验（不通过就送审）；'
        '其余占位值单独送审。所以占位值不用逐条审，需要你看的只有：',
        '',
        '1. **固定文字本身是否合适**——命中模板后，固定文字不经审核直接发出（第二、三部分）。',
        '2. **追溯展开是否符合实际**——展开错了只会让真实消息匹配不上、改为整条送审，不会漏审；但为了清单准确，最好确认一遍（第四部分）。',
        '',
        f'## 二、固定文字里出现敏感字样的模板（{len(hits)} 处）',
        '',
        '字样表是粗筛用的，会有误报（例如「死循环」里的「死」）；请确认这些文案能否由 bot 直接发出。',
        '',
        '| 编号 | 位置 | 命中字样 | 上下文 |',
        '|---|---|---|---|',
    ]
    for e, found in hits:
        for w, (cat, ctx) in found.items():
            lines.append(f"| {e['id']} | `{e['file']}:{e['line']}` | {w}（{cat}） | {ctx} |")
    lines += [
        '',
        f'## 三、固定文字里含链接的模板（{len(urls)} 处）',
        '',
        '实测群里可以发送 https 链接、只限制 `mqqapi://`；请确认这些链接适合由 bot 直接发出。',
        '',
        '| 编号 | 位置 | 链接 |',
        '|---|---|---|',
    ]
    for e, links in urls:
        lines.append(f"| {e['id']} | `{e['file']}:{e['line']}` | " + '<br>'.join(f'`{u}`' for u in links) + ' |')
    lines += [
        '',
        f'## 四、含追溯展开的模板（{len(traced)} 处）',
        '',
        '这些模板里有一部分文字是脚本从函数返回值或局部变量追溯来的（调用处的实参见下表），请对照草稿确认展开结果。',
        '',
        '| 编号 | 位置 | 调用处的实参 |',
        '|---|---|---|',
    ]
    for e in traced:
        arg = re.sub(r'\s+', ' ', e['arg'])
        arg = (arg[:80] + '…') if len(arg) > 80 else arg
        arg = arg.replace('|', r'\|')
        lines.append(f"| {e['id']} | `{e['file']}:{e['line']}` | `{arg}` |")
    cats: dict[str, list] = {}
    for e in manual:
        cats.setdefault(e['category'], []).append(e['id'])
    lines += [
        '',
        f'## 五、不进白名单、整条送审的调用（{len(manual)} 处）',
        '',
        '这些调用照常整条送审，不需要你处理；如果想让其中某些也免审，再告诉我。',
        '',
    ]
    for cat, ids in cats.items():
        lines.append(f'- {cat}（{len(ids)} 处）：' + '、'.join(ids))
    lines.append('')
    Path(sys.argv[3]).write_text('\n'.join(lines), encoding='utf-8')
    print(f'hits={len(hits)} urls={len(urls)} traced={len(traced)} manual={len(manual)}')


if __name__ == '__main__':
    main()
