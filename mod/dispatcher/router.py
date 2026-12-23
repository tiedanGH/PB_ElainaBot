"""PB 指令识别与前缀改写(D18),以及 PB 输出里指令提示的改写(N23)。

官方机器人这边用户只发「/ + PB 指令名」;服务器上 PB 所在的 Mirai Console 指令前缀是可配置的
(生产为 #),转给 Overflow 时把开头的 / 换成那个前缀。Mirai Console 匹配指令名前统一转小写,
所以英文指令名这里也不区分大小写;它解析指令时会跳过引用、但不跳过 @,开头的 @bot 必须先去掉。

只转发「/ + 指令名」意味着交给 PB 的文字一定以「前缀 + 字母或汉字」开头,不会碰上快捷前缀(## 等)
与自定义运行(以 run 开头的普通消息)。
"""

from __future__ import annotations

import re

# PB 注册的指令主名与别名(MiraiCompilerFramework.kt 注册的 6 个指令)
COMMAND_NAMES: tuple[str, ...] = (
    'pastebin', 'pb', '代码',
    'run', '运行',
    'bucket', 'bk', '存储库',
    'image', 'img', '图片',
    'glot', 'jcc',
    'favorite', 'fav', 'f', '收藏',
)

_NAMES_ALT = '|'.join(re.escape(n) for n in sorted(COMMAND_NAMES, key=len, reverse=True))
_COMMAND_RE = re.compile(rf'^/({_NAMES_ALT})(?=\s|$)', re.IGNORECASE)
# 开头的 @ 标记:官方事件正文里写作 <@openid> 或 <@!openid>
_LEADING_MENTION_RE = re.compile(r'^\s*<@!?([^>\s]+)>\s*')
# 指令提示后面允许紧跟的右引号、右括号
_CLOSERS = '」』”’)）】]'


# 参数可以紧跟在 /绑定 后面;不带 / 时后面只能是数字,「绑定手机号」这样的聊天不算指令
BIND_PATTERN = r'^(?:/绑定(?=\s|\d|$)|绑定(?=\s*\d*\s*$))\s*(?P<qq>.*?)\s*$'
_BIND_RE = re.compile(BIND_PATTERN, re.DOTALL)
_BIND_GROUP_RE = re.compile(r'^/?绑定群(?=\s|$)')


def strip_leading_mentions(text: str, other_ids) -> tuple[str, bool]:
    """去掉开头连续的 @bot 标记与空白;返回 (剩余文字, 是否去掉过 @bot)。

    机器人自己在正文里的 id 可能是与 mentions[].id 不同的「虚拟」id,所以按排除法认:
    other_ids 是 mentions 里除机器人自己(is_you)以外的对象,开头 @ 的是它们就停下。
    """
    s = text or ''
    stripped = False
    while True:
        m = _LEADING_MENTION_RE.match(s)
        if not m or m.group(1) in other_ids:
            break
        s = s[m.end():]
        stripped = True
    return s.lstrip(), stripped


def bind_argument(text: str) -> str | None:
    """/绑定 后面的内容(没有时是空串);不是这条指令时返回 None。"""
    m = _BIND_RE.match(text or '')
    return m.group('qq') if m else None


def is_own_command(text: str) -> bool:
    """本插件自己的指令(/绑定、/绑定群),由各自的 handler 处理。"""
    return bind_argument(text) is not None or bool(_BIND_GROUP_RE.match(text or ''))


def match_command(text: str) -> str | None:
    """文字以「/ + PB 指令名」开头(后面是空白或结尾)时返回指令名,否则 None。"""
    m = _COMMAND_RE.match(text or '')
    return m.group(1) if m else None


def rewrite_prefix(text: str, prefix: str) -> str:
    """把开头的 / 换成 PB 端前缀;调用前须已确认 match_command 命中。"""
    return prefix + text[1:]


def hint_pattern(prefix: str) -> re.Pattern | None:
    """PB 输出里「前缀 + 指令名」的指令提示;前缀本身就是 / 时不需要改写。

    前缀前面不能是字母、数字或前缀字符本身(#glot-ssr-data、#f8f9fa 这类 CSS 写法、## 快捷前缀不会被改),
    指令名后面必须是空白、结尾或右引号右括号。
    """
    if not prefix or prefix == '/':
        return None
    before = ''.join(sorted(set(prefix)))
    return re.compile(
        rf'(?<![A-Za-z0-9{re.escape(before)}]){re.escape(prefix)}(?=(?:{_NAMES_ALT})(?:\s|$|[{re.escape(_CLOSERS)}]))',
        re.IGNORECASE)


def rewrite_hints(text: str, prefix: str) -> str:
    """N23:PB 回复里的「#pb」「#run」等指令提示改回「/pb」「/run」。"""
    pattern = hint_pattern(prefix)
    if pattern is None or not text:
        return text
    return pattern.sub('/', text)
