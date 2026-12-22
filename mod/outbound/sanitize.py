"""PB 输出的解析与文字的安全转换:拆消息段、指令提示改写(N23)、@ 标记的全角替换(N24)、mqqapi:// 过滤。

PB 的输出完全由用户代码决定,文字里可能夹带官方平台会解析的 @ 标记:@用户 ``<qqbot-at-user id=... />``、
@全体 ``<qqbot-at-everyone />`` 以及旧写法 ``<@openid>``。不处理的话,任何人都能绕过绑定表随意 @ 人或 @全体,
所以发出前把这些标记的尖括号换成全角「＜」「＞」,平台就只当普通文字显示。只有本插件从 OneBot 的 at 段
生成的 ``<qqbot-at-user>`` 保留(它在这一步之后才拼进去)。不带尖括号的旧写法 @everyone 按约定不处理。

mqqapi:// 是平台唯一禁止发送的链接协议(40054010),把冒号换成全角,让它变成普通文字。

Markdown 语法本身不处理:PB 正在适配官方 Markdown。
"""

from __future__ import annotations

import re

from ..dispatcher import router

# <qqbot-at-user ...>、</qqbot-at-user>、<qqbot-at-everyone .../>,允许空白与大小写变化;没有右尖括号也要中和左尖括号
_QQBOT_AT_RE = re.compile(r'<(\s*/?\s*qqbot-at-(?:user|everyone)\b[^<>]*)(>?)', re.IGNORECASE)
# 旧写法 <@openid>、<@!openid>、<@everyone>
_LEGACY_AT_RE = re.compile(r'<(\s*@[^<>]*)(>?)')
_MQQAPI_RE = re.compile(r'mqqapi(\s*):(\s*)//', re.IGNORECASE)


def segments(message) -> list[dict]:
    """OneBot 消息 → 消息段列表;纯字符串与单个消息段也接受。"""
    if isinstance(message, str):
        return [{'type': 'text', 'data': {'text': message}}]
    if isinstance(message, dict):
        return [message]
    return [s for s in (message or []) if isinstance(s, dict)]


def _fullwidth(m: re.Match) -> str:
    return '＜' + m.group(1) + ('＞' if m.group(2) else '')


def neutralize_mentions(text: str) -> str:
    """N24:把 PB 文字里自带的 @用户、@全体标记的尖括号换成全角。"""
    if not text or '<' not in text:
        return text
    text = _QQBOT_AT_RE.sub(_fullwidth, text)
    return _LEGACY_AT_RE.sub(_fullwidth, text)


def filter_mqqapi(text: str) -> str:
    if not text:
        return text
    return _MQQAPI_RE.sub(lambda m: m.group(0).replace(':', '：', 1), text)


def sanitize_pb_text(text: str, prefix: str) -> str:
    """PB 发出的一段文字在送审、白名单比对与发送之前的统一转换。"""
    text = router.rewrite_hints(text or '', prefix)
    text = neutralize_mentions(text)
    return filter_mqqapi(text)
