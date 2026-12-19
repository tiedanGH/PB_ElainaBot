"""从 PB 源码提取硬编码回复模板，生成白名单草稿（Markdown + JSON）。

用法: python -I extract_pb_templates.py <PB 源码根目录> <输出 md> <输出 json>

只做静态提取：sendQuoteReply / sendMessage 调用的实参能化为「字符串字面量 + 占位符」时生成模板，
if / when 分支展开为多个变体，PB 中名称唯一、值为字面量的常量直接代入；
其余（变量、函数返回值、buildString、运行结果等）分类列为需人工处理。
"""

from __future__ import annotations

import json
import re
import sys
from itertools import product
from pathlib import Path

CALL_RE = re.compile(r'\b(sendQuoteReply|sendMessage)\s*\(')
IDENT_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
CONST_RE = re.compile(r'^\s*(?:(?:private|internal|public)\s+)?const\s+val\s+(\w+)\s*=\s*(.+?)\s*$', re.M)
MAX_VARIANTS = 16
CONSTS: dict[str, str] = {}
CONST_FILE: dict[str, str] = {}
SCOPE: set[str] = set()   # 当前文件可直接代入的常量名（同文件定义或显式 import）
SOURCES: dict[str, str] = {}          # 文件 → 去掉注释后的源码
FUNCS: dict[str, list] = {}           # 函数名 → 定义（返回表达式所在区间）
CTX = {'file': '', 'src': '', 'pos': 0, 'depth': 0, 'traced': False}
MAX_TRACE_DEPTH = 3
MAX_TRACE_VARIANTS = 8


class Complex(Exception):
    """实参无法静态化为模板。"""


# ---------------------------------------------------------------- 扫描工具

def skip_string(src: str, j: int) -> int:
    """src[j] 为 '"'，返回字符串字面量结束后的位置（支持原始字符串与 ${} 模板）。"""
    if src.startswith('"""', j):
        k = j + 3
        while k < len(src):
            if src.startswith('"""', k):
                k += 3
                while k < len(src) and src[k] == '"':
                    k += 1
                return k
            if src.startswith('${', k):
                k = skip_template_expr(src, k + 2)
                continue
            k += 1
        return k
    k = j + 1
    while k < len(src):
        c = src[k]
        if c == '\\':
            k += 2
            continue
        if c == '"':
            return k + 1
        if src.startswith('${', k):
            k = skip_template_expr(src, k + 2)
            continue
        k += 1
    return k


def skip_template_expr(src: str, k: int) -> int:
    """k 指向 '${' 之后，返回匹配 '}' 之后的位置。"""
    depth = 1
    while k < len(src):
        c = src[k]
        if c == '"':
            k = skip_string(src, k)
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1
    return k


def skip_char_literal(src: str, j: int) -> int:
    k = j + 1
    if k < len(src) and src[k] == '\\':
        k += 2
        while k < len(src) and src[k] != "'":
            k += 1
        return k + 1
    return k + 2


def find_matching(src: str, i: int) -> int:
    """src[i] 为开括号，返回匹配闭括号的位置。"""
    depth = 0
    j = i
    while j < len(src):
        c = src[j]
        if c == '"':
            j = skip_string(src, j)
            continue
        if c == "'":
            j = skip_char_literal(src, j)
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def strip_comments(src: str) -> str:
    """把注释替换为空白，保留换行、字符串与行号。"""
    out = list(src)
    j = 0
    while j < len(src):
        c = src[j]
        if c == '"':
            j = skip_string(src, j)
            continue
        if c == "'":
            j = skip_char_literal(src, j)
            continue
        if src.startswith('//', j):
            nl = src.find('\n', j)
            end = len(src) if nl == -1 else nl
            for k in range(j, end):
                out[k] = ' '
            j = end
            continue
        if src.startswith('/*', j):
            end = src.find('*/', j)
            end = len(src) if end == -1 else end + 2
            for k in range(j, end):
                if out[k] != '\n':
                    out[k] = ' '
            j = end
            continue
        j += 1
    return ''.join(out)


def top_level_positions(src: str, token: str) -> list[int]:
    """token 在顶层（不在括号、字符串内）出现的位置。"""
    found, depth, j = [], 0, 0
    while j < len(src):
        c = src[j]
        if c == '"':
            j = skip_string(src, j)
            continue
        if c == "'":
            j = skip_char_literal(src, j)
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            depth -= 1
        elif depth == 0 and src.startswith(token, j):
            found.append(j)
            j += len(token)
            continue
        j += 1
    return found


# ---------------------------------------------------------------- 常量

def collect_consts(src_root: Path) -> None:
    """收集名称唯一、值为字符串或数字字面量的常量。"""
    seen: dict[str, set] = {}
    where: dict[str, set] = {}
    for path in src_root.rglob('*.kt'):
        rel = path.relative_to(src_root).as_posix()
        for name, value in CONST_RE.findall(strip_comments(path.read_text(encoding='utf-8'))):
            seen.setdefault(name, set()).add(value.rstrip(';'))
            where.setdefault(name, set()).add(rel)
    for name, values in seen.items():
        if len(values) != 1 or len(where[name]) != 1:
            continue
        value = next(iter(values))
        if re.fullmatch(r'"[^"$\\]*"', value):
            CONSTS[name] = value[1:-1]
        elif re.fullmatch(r'\d[\d_]*L?', value):
            CONSTS[name] = value.replace('_', '').rstrip('L')
        else:
            continue
        CONST_FILE[name] = next(iter(where[name]))


def file_scope(rel: str, src: str) -> set[str]:
    """同文件定义的常量，加上按名称显式 import 的常量。"""
    scope = {n for n, f in CONST_FILE.items() if f == rel}
    for name in re.findall(r'^import\s+[\w.]+\.(\w+)\s*$', src, re.M):
        if name in CONSTS:
            scope.add(name)
    return scope


def resolve_const(expr: str) -> str | None:
    """只代入能确定指向的常量：当前文件可见的裸名，或带限定名的引用。"""
    expr = expr.strip()
    m = re.fullmatch(r'(?:[A-Za-z_]\w*\.)+([A-Z][A-Z0-9_]*)', expr)
    if m and m.group(1) in CONSTS:
        return CONSTS[m.group(1)]
    if re.fullmatch(r'[A-Z][A-Z0-9_]*', expr) and expr in SCOPE:
        return CONSTS[expr]
    return None


# ---------------------------------------------------------------- 表达式解析
# 结果统一表示为「变体列表」：每个变体是片段列表，片段为 ('lit', 文本) 或 ('ph', 表达式)。

def concat(a: list, b: list) -> list:
    variants = [x + y for x, y in product(a, b)]
    if len(variants) > MAX_VARIANTS:
        raise Complex('变体过多')
    return variants


def placeholder(expr: str) -> list:
    """占位符：能确定的常量直接代入；能追溯到含固定文字的函数返回值或局部变量时展开。"""
    expr = expr.strip()
    value = resolve_const(expr)
    if value is not None:
        return [[('lit', value)]]
    if CTX['depth'] < MAX_TRACE_DEPTH:
        traced = None
        m = re.fullmatch(r'(?:[\w.]+\.)?(\w+)\((.*)\)', expr, re.S)
        if m and is_single_call(expr):
            traced = trace_function(m.group(1))
        elif re.fullmatch(r'[a-z]\w*', expr):
            traced = trace_var(expr)
        if traced and has_text_literal(traced):
            CTX['traced'] = True
            return traced
    return [[('ph', expr)]]


def has_text_literal(variants: list) -> bool:
    return any(s[0] == 'lit' and re.search(r'[一-鿿A-Za-z]', s[1]) for v in variants for s in v)


def is_single_call(expr: str) -> bool:
    """整个表达式是一次函数调用（第一个括号与末尾括号配对）。"""
    idx = expr.find('(')
    return idx > 0 and find_matching(expr, idx) == len(expr) - 1


# ---------------------------------------------------------------- 追溯函数返回值与局部变量

FUN_DEF_RE = re.compile(r'\bfun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\(')


def stmt_end(src: str, i: int) -> int:
    """从 i 开始的表达式在何处结束（按 Kotlin 常见的换行续写习惯判断）。"""
    depth = 0
    j = i
    n = len(src)
    while j < n:
        c = src[j]
        if c == '"':
            j = skip_string(src, j)
            continue
        if c == "'":
            j = skip_char_literal(src, j)
            continue
        if c in '([{':
            depth += 1
        elif c in ')]}':
            if depth == 0:
                return j
            depth -= 1
        elif c == ';' and depth == 0:
            return j
        elif c == '\n' and depth == 0:
            line_start = src.rfind('\n', 0, j) + 1
            cur = src[line_start:j].rstrip()
            k = j + 1
            while k < n and src[k] in ' \t\r\n':
                k += 1
            if (cur.endswith(('+', '(', '->', ',', '=', '?:', '&&', '||', '{'))
                    or src.startswith(('+', '.', '?:', '?.'), k)
                    or re.match(r'else\b', src[k:k + 5])):
                j += 1
                continue
            return j
        j += 1
    return n


def collect_functions(src_root: Path) -> None:
    """记录每个函数返回表达式的位置：表达式体取 = 之后，代码块体取每个 return 之后。"""
    for path in src_root.rglob('*.kt'):
        rel = path.relative_to(src_root).as_posix()
        src = strip_comments(path.read_text(encoding='utf-8'))
        SOURCES[rel] = src
        for m in FUN_DEF_RE.finditer(src):
            p_close = find_matching(src, m.end() - 1)
            if p_close == -1:
                continue
            k = p_close + 1
            rtype = re.match(r'\s*(?::\s*([\w.<>?, ]+?))?\s*(?=[={])', src[k:])
            if not rtype:
                continue
            returns_string = (rtype.group(1) or '').strip() in ('', 'String', 'String?')
            k += rtype.end()
            if src.startswith('=', k) and not src.startswith('==', k):
                ranges = [(k + 1, stmt_end(src, k + 1))]
            elif src.startswith('{', k):
                if not (rtype.group(1) or '').strip().startswith('String'):
                    continue
                b_end = find_matching(src, k)
                ranges = []
                for r in re.finditer(r'\breturn\b(?!@)[ \t]+', src[k + 1:b_end]):
                    s = k + 1 + r.end()
                    ranges.append((s, stmt_end(src, s)))
            else:
                continue
            if returns_string and ranges:
                FUNCS.setdefault(m.group(1), []).append({'file': rel, 'ranges': ranges})


def _parse_in(file: str, ranges: list) -> list | None:
    """在指定文件的上下文里解析若干表达式，结果合并为变体列表；失败返回 None。"""
    saved, saved_scope = dict(CTX), set(SCOPE)
    try:
        CTX.update(file=file, src=SOURCES[file], depth=saved['depth'] + 1)
        SCOPE.clear()
        SCOPE.update(file_scope(file, SOURCES[file]))
        variants: list = []
        for s, e in ranges:
            expr = SOURCES[file][s:e].strip()
            if expr == 'null':
                continue  # 返回 null 表示没有消息，不构成变体
            CTX['pos'] = s
            # 空字符串也要保留（如 var x = "" 后按条件再赋值），否则会漏掉「不带前缀」的变体
            variants += Parser(expr).parse_all()
            if len(variants) > MAX_TRACE_VARIANTS:
                return None
        return variants or None
    except Complex:
        return None
    finally:
        traced = CTX['traced']
        CTX.clear()
        CTX.update(saved)
        CTX['traced'] = saved['traced'] or traced
        SCOPE.clear()
        SCOPE.update(saved_scope)


def trace_function(name: str) -> list | None:
    defs = FUNCS.get(name, [])
    if len(defs) != 1:
        return None  # 没找到或重名，不猜
    return _parse_in(defs[0]['file'], defs[0]['ranges'])


def trace_var(name: str) -> list | None:
    """在调用处所在函数里找局部变量的赋值；有 += 追加的不追溯。"""
    src, pos = CTX['src'], CTX['pos']
    fstart = max(src.rfind('fun ', 0, pos), 0)
    region = src[fstart:pos]
    n = re.escape(name)
    if re.search(rf'(?<![\w.]){n}\s*\+=', region):
        return None
    starts = [fstart + m.end() for m in re.finditer(rf'\b(?:val|var)\s+{n}\b\s*(?::[^=\n]+)?=(?!=)', region)]
    starts += [fstart + m.end() for m in re.finditer(rf'[\n{{;}}]\s*{n}\s*=(?!=)', region)]
    if not starts:
        return None
    return _parse_in(CTX['file'], [(s, stmt_end(src, s)) for s in starts])


def parse_string_literal(text: str) -> list:
    """把一个字符串字面量（含引号）解析为变体列表。"""
    raw = text.startswith('"""')
    body = text[3:-3] if raw else text[1:-1]
    variants = [[]]
    segs: list = []
    buf: list = []

    def flush():
        if buf:
            segs.append(('lit', ''.join(buf)))
            buf.clear()

    k = 0
    while k < len(body):
        c = body[k]
        if not raw and c == '\\':
            nxt = body[k + 1] if k + 1 < len(body) else ''
            if nxt == 'u':
                buf.append(chr(int(body[k + 2:k + 6], 16)))
                k += 6
                continue
            mapping = {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', '"': '"', "'": "'", '\\': '\\', '$': '$'}
            buf.append(mapping.get(nxt, nxt))
            k += 2
            continue
        if c == '$' and body.startswith('${', k):
            end = skip_template_expr(body, k + 2)
            expr = body[k + 2:end - 1].strip()
            flush()
            variants = concat([v + segs for v in variants], parse_inline(expr))
            segs = []
            k = end
            continue
        if c == '$':
            m = IDENT_RE.match(body, k + 1)
            if m:
                flush()
                segs.extend(placeholder(m.group(0))[0])
                k = m.end()
                continue
        buf.append(c)
        k += 1
    flush()
    return [v + segs for v in variants]


def parse_inline(expr: str) -> list:
    """${...} 内的表达式：含字符串字面量时尝试展开（如 if 两支都是字面量），否则整体作为占位符。

    不含字面量的表达式（如 `num + 1`）是普通运算，不能按字符串拼接拆开。
    """
    if '"' not in expr:
        return placeholder(expr)
    try:
        return Parser(expr).parse_all()
    except Complex:
        return placeholder(expr)


class Parser:
    """解析 Kotlin 字符串拼接表达式的一个子集。"""

    def __init__(self, src: str):
        self.src = src
        self.i = 0

    def ws(self):
        while self.i < len(self.src) and self.src[self.i].isspace():
            self.i += 1

    def peek_word(self, word: str) -> bool:
        self.ws()
        if not self.src.startswith(word, self.i):
            return False
        end = self.i + len(word)
        return end >= len(self.src) or not (self.src[end].isalnum() or self.src[end] == '_')

    def parse_all(self) -> list:
        result = self.parse_expr()
        self.ws()
        if self.i != len(self.src):
            raise Complex('有未识别的尾部')
        return result

    def parse_expr(self, stop_at_else: bool = False) -> list:
        result = self.parse_term(stop_at_else)
        while True:
            self.ws()
            if self.i < len(self.src) and self.src[self.i] == '+':
                self.i += 1
                result = concat(result, self.parse_term(stop_at_else))
                continue
            return result

    def parse_term(self, stop_at_else: bool) -> list:
        self.ws()
        if self.i >= len(self.src):
            raise Complex('缺少操作数')
        c = self.src[self.i]
        if c == '"':
            end = skip_string(self.src, self.i)
            literal = self.src[self.i:end]
            self.i = end
            variants = parse_string_literal(literal)
            if self.src.startswith('.trimIndent()', self.i):
                self.i += len('.trimIndent()')
                variants = [trim_indent(v) for v in variants]
            elif self.i < len(self.src) and self.src[self.i] == '.':
                raise Complex('字符串后接方法调用')
            return variants
        if self.peek_word('if'):
            return self.parse_if()
        if self.peek_word('when'):
            return self.parse_when()
        if c == '(':
            end = find_matching(self.src, self.i)
            inner = self.src[self.i + 1:end]
            self.i = end + 1
            if self.i < len(self.src) and self.src[self.i] == '.':
                raise Complex('括号后接方法调用')
            if '"' not in inner:
                return placeholder(inner.strip())  # 括号内是普通运算，整体作为一个值
            return Parser(inner).parse_all()
        return self.parse_other(stop_at_else)

    def parse_if(self) -> list:
        self.ws()
        self.i += 2
        self.ws()
        if self.i >= len(self.src) or self.src[self.i] != '(':
            raise Complex('if 缺少条件')
        self.i = find_matching(self.src, self.i) + 1
        first = self.parse_branch()
        if not self.peek_word('else'):
            raise Complex('if 缺少 else')
        self.ws()
        self.i += 4
        second = self.parse_branch()
        variants = first + second
        if len(variants) > MAX_VARIANTS:
            raise Complex('变体过多')
        return variants

    def parse_when(self) -> list:
        self.ws()
        self.i += 4
        self.ws()
        if self.i < len(self.src) and self.src[self.i] == '(':
            self.i = find_matching(self.src, self.i) + 1
            self.ws()
        if self.i >= len(self.src) or self.src[self.i] != '{':
            raise Complex('when 语法不完整')
        end = find_matching(self.src, self.i)
        block = self.src[self.i + 1:end]
        self.i = end + 1
        arrows = top_level_positions(block, '->')
        if not arrows:
            raise Complex('when 没有分支')
        variants: list = []
        for idx, pos in enumerate(arrows):
            if idx + 1 < len(arrows):
                stop = block.rfind('\n', 0, arrows[idx + 1])
                if stop <= pos:
                    raise Complex('when 分支写在同一行')
            else:
                stop = len(block)
            branch = block[pos + 2:stop].strip()
            if branch.startswith('{'):
                close = find_matching(branch, 0)
                branch = branch[1:close].strip()
            variants += Parser(branch).parse_all()
            if len(variants) > MAX_VARIANTS:
                raise Complex('变体过多')
        return variants

    def parse_branch(self) -> list:
        self.ws()
        if self.i < len(self.src) and self.src[self.i] == '{':
            end = find_matching(self.src, self.i)
            inner = self.src[self.i + 1:end].strip()
            self.i = end + 1
            return Parser(inner).parse_all()
        return self.parse_expr(stop_at_else=True)

    def parse_other(self, stop_at_else: bool) -> list:
        """其他表达式（变量、调用链）：读到顶层 '+'、顶层 else 或结尾为止，作为占位符。"""
        start = self.i
        while self.i < len(self.src):
            c = self.src[self.i]
            if c == '"':
                self.i = skip_string(self.src, self.i)
                continue
            if c == "'":
                self.i = skip_char_literal(self.src, self.i)
                continue
            if c in '([{':
                self.i = find_matching(self.src, self.i) + 1
                continue
            if c == '+':
                break
            if stop_at_else and self.peek_word('else'):
                break
            if c.isspace():
                save = self.i
                self.ws()
                if self.i >= len(self.src) or self.src[self.i] == '+' or (stop_at_else and self.peek_word('else')):
                    break
                nxt = self.src[self.i]
                if nxt == '{':
                    continue  # 尾随 lambda
                if nxt in '.?:':
                    continue  # 换行续写的调用链、?: 运算
                self.i = save
                raise Complex('占位表达式中含中缀语法')
            self.i += 1
        expr = self.src[start:self.i].strip()
        if not expr:
            raise Complex('空表达式')
        head = re.match(r'[\w.]+', expr)
        if head and head.group(0) in ('buildString', 'buildMessageChain', 'buildForwardMessage'):
            raise Complex(head.group(0))
        return placeholder(expr)


def trim_indent(segs: list) -> list:
    """对原始字符串应用 trimIndent（仅处理纯字面量部分的缩进）。"""
    text = ''.join(s[1] if s[0] == 'lit' else '\0' for s in segs)
    lines = text.split('\n')
    if lines and not lines[0].strip():
        lines = lines[1:]
    if lines and not lines[-1].strip():
        lines = lines[:-1]
    indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    cut = min(indents) if indents else 0
    text = '\n'.join(l[cut:] for l in lines)
    out, phs = [], [s[1] for s in segs if s[0] == 'ph']
    parts = text.split('\0')
    for idx, part in enumerate(parts):
        if part:
            out.append(('lit', part))
        if idx < len(parts) - 1:
            out.append(('ph', phs[idx]))
    return out


def merge_literals(segs: list) -> list:
    out: list = []
    for kind, value in segs:
        if kind == 'lit' and out and out[-1][0] == 'lit':
            out[-1] = ('lit', out[-1][1] + value)
        elif kind == 'lit' and not value:
            continue
        else:
            out.append((kind, value))
    return out


# ---------------------------------------------------------------- 分类

EXEMPT_PREFIX = '免审'
NUMERIC_TAIL = (r'size|length|count|total|totalLimit|user|userLimit|slot|limit|index|num|id|threads|start|end'
                r'|max\w*|min\w*|TIMEOUT_SECONDS|VERSION|seconds|minutes|hours|days')
TYPE_RULES = [
    ('免审：指令前缀（PB 端为 #，比对前已改写为 /，见 PLAN N23）', re.compile(r'^commandPrefix$')),
    ('免审：管理员配置', re.compile(r'^(platform|(PastebinConfig|SystemConfig|PlatformConfig|MailConfig|DockerConfig)\..+)$')),
    ('需审核：异常信息', re.compile(r'(?i)(^e\.|^e::|\be\.message|exception|throwable|cause|error\.message)')),
    ('免审：数字（运行时校验为纯数字）', re.compile(rf'^(?:[\w?]+[.?]+)*(?:{NUMERIC_TAIL})$|^[\w.]+\s*[-+*/]\s*\d+$', re.I)),
    ('免审：时间（运行时校验格式）', re.compile(r'^formatTime\(')),
    ('免审：QQ 号（运行时校验为纯数字）', re.compile(r'^(?:[\w?]+[.?]+)*(userID|ownerID|platformID|projectOwnerID|uid|qq)$', re.I)),
    ('需审核：用户自定义或含用户内容', re.compile(r'(?i)(name|alias|author|content|option|url|link|fuzzy|input|stdin|msg|message|text|title|desc|tag|nick|set|command|code|language|lang|key|value|password|share|keyword|args|param|format|output|file|path|project|target|caption|reason|info|result|list|join|problem|reply|hint|help|warning|token|mode|action|real|suggestion|changed|removed|ret)')),
]

RUNTIME_RE = re.compile(r'\b(forward\w*|image|markdownResult|audioData|msgToSend|output|base64Result|downloadResult|builder\.build|preMessage|extraText)\b')


# 免审类型在运行时的格式校验（值不符合就改为送审）
VALIDATORS = {
    '免审：指令前缀（PB 端为 #，比对前已改写为 /，见 PLAN N23）': r'^/$',
    '免审：管理员配置': r'^[A-Za-z0-9_]+$',
    '免审：数字（运行时校验为纯数字）': r'^-?\d+(\.\d+)*$',
    '免审：时间（运行时校验格式）': r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$',
    '免审：QQ 号（运行时校验为纯数字）': r'^([a-z]+_)?\d+$',
}

# 按文件指定的 PB 固定文字（N21，已确认免审）：(文件, 表达式) → (类型, 校验)
OVERRIDES = {
    ('command/pastebin/PbDangerCommands.kt', 'snapshot.label'):
        ('免审：备份时间（PB 生成）', r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$'),
    ('command/pastebin/PbDangerCommands.kt', 'snapshot.kind'):
        ('免审：备份类型（PB 固定文字）', r'^(每日|关机)$'),
    ('command/pastebin/PbDangerCommands.kt', 'target.label'):
        ('免审：回滚目标（PB 固定文字或用户 ID）', r'^(全部存储|global 数据|global|([a-z]+_)?\d+)$'),
    ('module/MailService.kt', 'prefix'):
        ('免审：邮件导出说明（PB 固定文字）', r'^\[请求使用邮件发送\]\n(存储数据|项目代码)导出成功（文件总长度：\d+）$'),
    ('module/MailService.kt', 'label'):
        ('免审：导出内容名称（PB 固定文字）', r'^(存储数据|项目代码)$'),
}


def classify(expr: str, file: str = '') -> dict:
    """返回占位符的类型与运行时校验（免审类型才有校验）。"""
    expr = expr.strip()
    if (file, expr) in OVERRIDES:
        label, validator = OVERRIDES[(file, expr)]
        return {'type': label, 'validator': validator}
    for label, pattern in TYPE_RULES:
        if pattern.search(expr):
            return {'type': label, 'validator': VALIDATORS.get(label)}
    return {'type': '需审核：未分类', 'validator': None}


def categorize_manual(arg: str, reason: str) -> str:
    head = re.match(r'[\w.]+', arg.strip())
    if reason in ('buildString', 'buildMessageChain', 'buildForwardMessage') or (head and head.group(0).startswith('build')):
        return '多段拼接（buildString 等）'
    if RUNTIME_RE.search(arg):
        return '运行结果或媒体（不进白名单）'
    return '变量或函数返回值（需追溯来源）'


# ---------------------------------------------------------------- 主流程

def render_template(segs: list) -> str:
    return ''.join(s[1] if s[0] == 'lit' else '{' + s[1] + '}' for s in segs)


def extract(src_root: Path) -> dict:
    collect_consts(src_root)
    collect_functions(src_root)
    entries, manual = [], []
    for path in sorted(src_root.rglob('*.kt')):
        rel = path.relative_to(src_root).as_posix()
        src = strip_comments(path.read_text(encoding='utf-8'))
        SCOPE.clear()
        SCOPE.update(file_scope(rel, src))
        for m in CALL_RE.finditer(src):
            line_no = src.count('\n', 0, m.start()) + 1
            line_start = src.rfind('\n', 0, m.start()) + 1
            prefix = src[line_start:m.start()]
            if re.search(r'\bfun\b', prefix):
                continue
            open_idx = m.end() - 1
            close_idx = find_matching(src, open_idx)
            if close_idx == -1:
                continue
            arg = src[open_idx + 1:close_idx].strip()
            if not arg:
                continue
            record = {'file': rel, 'line': line_no, 'call': m.group(1), 'arg': arg}
            CTX.update(file=rel, src=src, pos=open_idx, depth=0, traced=False)
            try:
                variants = [merge_literals(v) for v in Parser(arg).parse_all()]
            except Complex as exc:
                record['reason'] = str(exc)
                record['category'] = categorize_manual(arg, str(exc))
                manual.append(record)
                continue
            if not any(s[0] == 'lit' and re.search(r'[一-鿿A-Za-z]', s[1]) for v in variants for s in v):
                record['reason'] = '实参不含文字字面量'
                record['category'] = categorize_manual(arg, '')
                manual.append(record)
                continue
            phs = sorted({s[1] for v in variants for s in v if s[0] == 'ph'})
            record['traced'] = CTX['traced']
            record['variants'] = [render_template(v) for v in variants]
            record['segments'] = [[list(s) for s in v] for v in variants]
            record['placeholders'] = {p: classify(p, rel) for p in phs}
            entries.append(record)
    for idx, e in enumerate(entries, 1):
        e['id'] = f'T{idx:04d}'
    for idx, e in enumerate(manual, 1):
        e['id'] = f'M{idx:04d}'
    return {'templates': entries, 'manual': manual, 'consts': CONSTS}


def write_markdown(data: dict, out: Path) -> None:
    templates, manual = data['templates'], data['manual']
    n_var = sum(len(e['variants']) for e in templates)
    types = lambda e: [v['type'] for v in e['placeholders'].values()]
    pure = [e for e in templates if not e['placeholders']]
    exempt = [e for e in templates if e['placeholders'] and all(t.startswith(EXEMPT_PREFIX) for t in types(e))]
    pending = [e for e in templates if any(t.startswith('待确认') for t in types(e))]
    audited = [e for e in templates if any(t.startswith('需审核') for t in types(e))]
    qq = [e for e in templates if any('QQ 号' in t for t in types(e))]
    exc = [e for e in templates if any('异常信息' in t for t in types(e))]
    cats: dict[str, list] = {}
    for e in manual:
        cats.setdefault(e['category'], []).append(e)
    lines = [
        '# PB 硬编码回复白名单草稿',
        '',
        '> 由脚本从 PB 源码静态提取，供人工审阅；尚未投入使用。',
        '>',
        '> 匹配规则：一条回复必须整条匹配某个模板的某个变体（固定部分逐字一致）才算命中，匹配不上的回复整条送审。',
        '> `{…}` 是占位符：「免审」类的值在运行时必须通过格式校验（每个免审占位符后面列出了校验规则），'
        '校验不过就改为送审；「需审核」类的值单独送审，结果按值缓存；「待确认」类在你确认前按需审核处理。',
        '>',
        '> 占位符类型由脚本按变量名推测，**仅供参考，必须逐条人工确认**。',
        '',
        '## 统计',
        '',
        f'- 自动生成模板：{len(templates)} 处调用，共 {n_var} 个变体；其中 {sum(1 for e in templates if e.get("traced"))} 处含从函数返回值或局部变量追溯展开的内容（标「含追溯展开」，需重点确认）',
        f'- 命中后完全不送审：{len(pure) + len(exempt)} 处（纯文本 {len(pure)} 处，占位符全为免审类 {len(exempt)} 处）',
        f'- 含需审核占位符：{len(audited)} 处；含待确认占位符：{len(pending)} 处',
        f'- 含 QQ 号占位符：{len(qq)} 处（按决定不打码，校验为纯数字后免审）',
        f'- 含异常信息占位符：{len(exc)} 处（送审，不脱敏）',
        f'- 需人工处理：{len(manual)} 处（' + '，'.join(f'{k} {len(v)}' for k, v in cats.items()) + '）',
        '- 常量只在能确定指向时代入（同文件定义、显式 import 或带限定名的引用），否则保留为占位符',
        '',
        '## 一、自动生成的模板',
        '',
    ]
    current = None
    for e in templates:
        if e['file'] != current:
            current = e['file']
            lines += [f'### {current}', '']
        lines.append(f"#### {e['id']} · 第 {e['line']} 行 · `{e['call']}`"
                     + (f" · {len(e['variants'])} 个变体" if len(e['variants']) > 1 else '')
                     + (' · 含追溯展开（需确认）' if e.get('traced') else ''))
        lines.append('')
        for idx, v in enumerate(e['variants'], 1):
            if len(e['variants']) > 1:
                lines.append(f'变体 {idx}：')
            lines += ['```text', v, '```']
        if e['placeholders']:
            lines.append('')
            for p, info in e['placeholders'].items():
                check = f"（校验：`{info['validator']}`）" if info['validator'] else ''
                lines.append(f"- `{{{p}}}`：{info['type']}{check}")
        lines.append('')
    lines += ['## 二、需人工处理', '', '这些调用的实参无法静态化为模板，默认整条送审；如需加入白名单，要人工追溯实参的来源。', '']
    for cat, items in cats.items():
        lines += [f'### {cat}（{len(items)} 处）', '']
        for e in items:
            arg = re.sub(r'\s+', ' ', e['arg'])
            if len(arg) > 150:
                arg = arg[:150] + '…'
            lines.append(f"- {e['id']} · `{e['file']}` 第 {e['line']} 行 · `{e['call']}`：`{arg}`")
        lines.append('')
    out.write_text('\n'.join(lines), encoding='utf-8')


def main() -> None:
    sys.stdout.reconfigure(encoding='utf-8')
    src_root, out_md, out_json = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    data = extract(src_root)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    write_markdown(data, out_md)
    t = data['templates']
    print(f"templates={len(t)} variants={sum(len(e['variants']) for e in t)} manual={len(data['manual'])}")
    cats: dict[str, int] = {}
    for e in data['manual']:
        cats[e['category']] = cats.get(e['category'], 0) + 1
    for k, v in cats.items():
        print(f'  {k}: {v}')
    print('consts:', data['consts'])


if __name__ == '__main__':
    main()
