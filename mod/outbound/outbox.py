"""出站记录:最近若干条出站消息(预演与真实发送都记),面板「出站记录」标签查看。

预演模式下这里就是全部去向:照常转换与审核,但不调用官方发送接口,只留下这条记录与一行日志。
图片只留缩略图,记录放在 state.persistent() 上,热重载不丢、重启清空。
"""

from __future__ import annotations

import base64
import io
import time
from collections import deque

from .. import state

CAPACITY = 300
_THUMB = 320


def _box() -> deque:
    return state.slot('outbox', lambda: deque(maxlen=CAPACITY))


def thumbnail(data: bytes) -> str:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        img.thumbnail((_THUMB, _THUMB))
        out = io.BytesIO()
        img.convert('RGB').save(out, 'JPEG', quality=70)
        return 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode()
    except Exception:
        return ''


def record(entry: dict) -> dict:
    entry = dict(entry)
    entry.setdefault('time', time.time())
    _box().appendleft(entry)
    return entry


def recent(limit: int = 100, *, appid: str = '', status: str = '') -> list[dict]:
    out = []
    for e in _box():
        if appid and e.get('appid') != appid:
            continue
        if status and e.get('status') != status:
            continue
        out.append(dict(e))
        if len(out) >= limit:
            break
    return out


def clear() -> None:
    _box().clear()
