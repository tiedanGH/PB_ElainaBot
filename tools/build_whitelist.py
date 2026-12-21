"""把审阅过的白名单草稿转成插件运行时读取的模板白名单 mod/audit/whitelist_templates.json。

用法: python -I build_whitelist.py <whitelist_draft.json> [输出 json，默认 mod/audit/whitelist_templates.json]

草稿由 extract_pb_templates.py 从 PB 源码生成。一个调用点的每个变体各成一条模板，ID 沿用草稿（有多个变体时
加 -1、-2…），src 记下 PB 源码位置。占位符按草稿的分类换成运行时类型（含义见 mod/audit/templates.py）：

  · 需审核类 → error（异常信息）/ user（其余，包括未分类）：命中后只把这些值送审
  · 免审类 → prefix / number / qq / time 用运行时内置的校验；管理员配置 → admin、其余 PB 固定文字 → fixed，
    带上草稿里的校验规则

免审类必须带校验规则，不认识的分类直接报错，不生成文件；固定文字里没有汉字或字母的变体不收（它会让几乎任意
短输出整条命中），这些回复在运行时整条送审。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / 'mod' / 'audit' / 'whitelist_templates.json'

AUDIT_PREFIX, EXEMPT_PREFIX = '需审核', '免审'
BUILTIN = {          # 免审分类 → 运行时内置校验的类型（草稿里的校验规则不再使用）
    '免审：指令前缀（PB 端为 #，比对前已改写为 /，见 PLAN N23）': 'prefix',
    '免审：数字（运行时校验为纯数字）': 'number',
    '免审：QQ 号（运行时校验为纯数字）': 'qq',
    '免审：时间（运行时校验格式）': 'time',
}
ADMIN = '免审：管理员配置'
MEANINGFUL = re.compile(r'[一-鿿A-Za-z]')


def placeholder(info: dict) -> dict:
    label = str(info.get('type') or '')
    if label.startswith(AUDIT_PREFIX):
        return {'ph': 'error' if '异常' in label else 'user'}
    if not label.startswith(EXEMPT_PREFIX):
        raise ValueError(f'不认识的占位符分类：{label!r}')
    if label in BUILTIN:
        return {'ph': BUILTIN[label]}
    validator = str(info.get('validator') or '')
    if not validator:
        raise ValueError(f'免审占位符缺少校验规则：{label}')
    pattern = validator[1:-1] if validator.startswith('^') and validator.endswith('$') else validator
    re.compile(pattern)
    return {'ph': 'admin' if label == ADMIN else 'fixed', 'pattern': pattern}


def convert(draft: dict) -> tuple[list[dict], list[str]]:
    """返回 (运行时模板, 没有收进来的变体：草稿 ID#变体序号)。"""
    out, skipped = [], []
    for entry in draft.get('templates') or []:
        kept: list[list[dict]] = []
        for n, variant in enumerate(entry.get('segments') or [], 1):
            segments = []
            for kind, value in variant:
                if kind == 'lit':
                    segments.append({'text': value})
                elif kind == 'ph':
                    if value not in entry['placeholders']:
                        raise ValueError(f"{entry['id']} 的占位符 {value!r} 没有分类")
                    segments.append(placeholder(entry['placeholders'][value]))
                else:
                    raise ValueError(f"{entry['id']} 有不认识的片段类型：{kind!r}")
            if not any('text' in s and MEANINGFUL.search(s['text']) for s in segments):
                skipped.append(f"{entry['id']}#{n}")
            elif segments not in kept:      # 分支只差在占位符的表达式上时，换成运行时类型后完全相同
                kept.append(segments)
        for n, segments in enumerate(kept, 1):
            tid = entry['id'] if len(kept) == 1 else f"{entry['id']}-{n}"
            out.append({'id': tid, 'src': f"{entry['file']}:{entry['line']}", 'segments': segments})
    return out, skipped


def dump(templates: list[dict]) -> str:
    """一行一条模板，PB 文案变化时 diff 只落在对应的行上。"""
    lines = [json.dumps(t, ensure_ascii=False) for t in templates]
    return '{"version": 1, "templates": [\n' + ',\n'.join(lines) + '\n]}\n'


def main() -> None:
    sys.stdout.reconfigure(encoding='utf-8')
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__.strip().splitlines()[2])
    draft = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    out_path = Path(sys.argv[2]) if len(sys.argv) == 3 else DEFAULT_OUT
    templates, skipped = convert(draft)
    with open(out_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(dump(templates))
    kinds: dict[str, int] = {}
    for t in templates:
        for s in t['segments']:
            if 'ph' in s:
                kinds[s['ph']] = kinds.get(s['ph'], 0) + 1
    print(f'templates={len(templates)} skipped={len(skipped)} -> {out_path}')
    print('placeholders:', kinds)
    if skipped:
        print('skipped:', ', '.join(skipped))


if __name__ == '__main__':
    main()
