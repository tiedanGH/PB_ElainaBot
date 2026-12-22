"""合并转发消息转长图:解析 Overflow 传来的节点、取得图片,交给 longimg 排版。

官方机器人没有合并转发,所以把各条内容按顺序画成图片,由 pipeline 审核通过后放进同一条 Markdown 发出:
  · 只有一条时排成一张长图(里面只有一张图片就直接用那张图);有多条时每张矮一些,方便翻看
  · 标题画在最前面,PB 的默认标题不显示;各条名字不同才显示名字;预览与摘要不显示
  · 动图只画第一帧,语音、视频与读不出来的图片换成固定说明
  · Overflow 不支持转发里再套转发,内层会被它丢掉:PB 的私聊主动消息这时只剩「【消息内容】」一行,补一句固定说明
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from .. import config, prompts, store
from . import longimg, media
from .sanitize import sanitize_pb_text, segments

DEFAULT_TITLES = frozenset({'运行结果', '输出过长，请查看聊天记录'})
_NESTED_HEAD = '【消息内容】'
_MAX_TEXT = 300_000                 # 最多处理的字符数,远多于张数上限内画得下的
# 一条转发消息里的图片:张数、合计字节(全部留在内存里等审核与绘制)、合计像素(决定解码与缩放的耗时)与读取总时间
_MAX_IMAGES = 50
_MAX_BYTES = 64 * 1024 * 1024
_MAX_PIXELS = 200_000_000
_LOAD_TIME = 60.0


class ForwardError(Exception):
    """转不了长图;说明只进日志与出站记录。"""


@dataclass(frozen=True)
class _Source:
    """还没有读取的图片。"""
    file: str


@dataclass
class _Node:
    name: str
    parts: list                     # 文字(str)、longimg.Note 或 _Source


@dataclass
class Converted:
    total: int                      # 转发消息里的条数
    kept: list                      # 会显示的内容,按顺序:文字(str)、固定说明(longimg.Note)、原图(media.Image)
    cut: bool = False               # 有内容放不下,没有显示
    problems: list[str] = field(default_factory=list)       # 没能显示的图片的原因
    lead: str = ''                  # 直接发原图时写在图片前面的标题
    album: longimg.Album | None = None                      # None 表示直接发原图
    pages: list = field(default_factory=list)

    @property
    def images(self) -> list[media.Image]:
        return [x for x in self.kept if isinstance(x, media.Image)]

    @property
    def audit_text(self) -> str:
        """送审的文字:会显示出来的全部内容,不含本插件的固定说明。"""
        return ''.join(x for x in self.kept if isinstance(x, str))

    def text(self, token: str) -> str:
        """留档与记录用的文字版,图片位置写成 token.format(序号)。"""
        out, n = [], 0
        for x in self.kept:
            if isinstance(x, media.Image):
                out.append(token.format(n))
                n += 1
            else:
                out.append(x if isinstance(x, str) else x.text + '\n')
        return ''.join(out)

    def render(self) -> list[media.Image]:
        """最终要发出的图片;会占用较长的 CPU 时间,放进工作线程跑。"""
        return self.images if self.album is None else self.album.render(self.pages)


# ──────── 解析节点 ──────────────────────────────────────────────────────

def _at_name(appid: str, qq: str) -> str:
    """图上没有真正的 @,写成昵称,没绑定的写 QQ 号。"""
    binding = store.user_by_qq(appid, qq) if qq.isdigit() else None
    return f'@{(binding or {}).get("nickname") or qq} '


def _line(text, prefix: str) -> str:
    """标题与名字:压成一行。"""
    return ' '.join(longimg.clean(sanitize_pb_text(str(text or '')[:_MAX_TEXT], prefix)).split())


def _parts(appid: str, content, prefix: str) -> list:
    parts: list = []
    texts: list[str] = []

    def flush() -> None:
        text = longimg.clean(''.join(texts))
        texts.clear()
        if text:
            parts.append(text)

    for seg in segments(content):
        kind = str(seg.get('type') or '')
        data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
        if kind == 'text':
            texts.append(sanitize_pb_text(str(data.get('text') or '')[:_MAX_TEXT], prefix))
        elif kind == 'at':
            qq = str(data.get('qq') or '').strip()
            if qq and qq != 'all':
                texts.append(_at_name(appid, qq))
        elif kind == 'image':
            flush()
            parts.append(_Source(str(data.get('file') or data.get('url') or '')))
        elif kind in ('record', 'video', 'forward', 'node'):
            flush()
            parts.append(longimg.Note({'record': prompts.NOTE_RECORD, 'video': prompts.NOTE_VIDEO}.get(kind, prompts.NOTE_NESTED)))
        # face、json 等其余类型与普通消息一样不显示
    flush()
    if parts and isinstance(parts[-1], str) and parts[-1].endswith(_NESTED_HEAD):
        parts.append(longimg.Note(prompts.NOTE_NESTED))
    return parts


def parse(appid: str, params: dict, prefix: str) -> tuple[str, list[_Node], int, bool]:
    """(标题, 有内容的各条, 总条数, 是否还有没解析的);默认标题返回空串,文字多到不可能画得下时不再往后解析。"""
    raw = [m for m in params.get('messages') or [] if isinstance(m, dict)]
    nodes, size, more = [], 0, False
    for item in raw:
        if size > _MAX_TEXT:
            more = True
            break
        data = item.get('data') if isinstance(item.get('data'), dict) else {}
        parts = _parts(appid, data.get('content'), prefix)
        size += sum(len(p) for p in parts if isinstance(p, str))
        if parts:
            nodes.append(_Node(_line(data.get('nickname') or data.get('name'), prefix), parts))
    title = _line(params.get('source'), prefix)
    return ('' if title in DEFAULT_TITLES else title), nodes, len(raw), more


# ──────── 取得图片 ──────────────────────────────────────────────────────

class _Pictures:
    """逐张读取图片,累计张数、大小与像素;超过上限后 full 为真。"""

    def __init__(self, cfg: dict):
        self.limit = min(int(cfg['image_max_mb']), int(cfg['image_total_mb'])) * 1024 * 1024
        self.dirs = cfg['local_image_dirs']
        self.deadline = time.monotonic() + _LOAD_TIME
        self.count = self.size = self.pixels = 0
        self.problems: list[str] = []

    @property
    def full(self) -> bool:
        return self.count >= _MAX_IMAGES or self.size >= _MAX_BYTES or self.pixels >= _MAX_PIXELS

    async def get(self, file: str) -> list:
        """图片来源 → 要画的内容;读不出来时是一句固定说明。"""
        self.count += 1
        try:
            data = await asyncio.wait_for(media.load(file, self.dirs), max(0.0, self.deadline - time.monotonic()))
            image, animated = await asyncio.to_thread(media.still, data)
            image = await asyncio.to_thread(media.compress, image, self.limit)
        except Exception as e:
            self.problems.append(f'{str(e) or type(e).__name__}（来源：{media.describe(file)}）')
            return [longimg.Note(prompts.NOTE_IMAGE_FAILED)]
        self.size += image.size
        self.pixels += image.width * image.height
        return [longimg.Note(prompts.NOTE_ANIMATED), image] if animated else [image]

    async def fill(self, parts: list) -> tuple[list, bool]:
        """把一条内容里的图片都读出来;返回 (内容, 是否因为图片太多而没读完)。"""
        out: list = []
        for part in parts:
            if not isinstance(part, _Source):
                out.append(part)
            elif self.full:
                return out, True
            else:
                out += await self.get(part.file)
        return out, False


# ──────── 转换 ──────────────────────────────────────────────────────────

async def convert(appid: str, params: dict) -> Converted | None:
    """转发消息 → 排好版、等待审核的长图;没有任何可显示的内容时返回 None,没法排版时抛 ForwardError。"""
    cfg = config.get()
    title, nodes, total, unread = parse(appid, params, cfg['pb_prefix'])
    if not nodes:
        return None
    single = len(nodes) == 1
    pictures = _Pictures(cfg)
    album: longimg.Album | None = None
    cut = False
    for i, node in enumerate(nodes):
        parts, cut = await pictures.fill(node.parts)
        if single and len(parts) == 1 and isinstance(parts[0], media.Image):
            return Converted(total, ([title + '\n'] if title else []) + parts, lead=title)
        if album is None:
            fonts = await asyncio.to_thread(longimg.load_fonts)
            if fonts is None:
                raise ForwardError('系统里没有可用的中文字体，请安装 fonts-noto-cjk 等中文字体')
            album = longimg.Album(fonts, title=title, named=len({n.name for n in nodes}) > 1,
                                  page_height=int(cfg['forward_single_height' if single else 'forward_page_height']),
                                  most=int(cfg['forward_max_images']))
        room = await asyncio.to_thread(album.add, node.name, parts) if parts else False
        if cut or not room:
            cut = cut or i + 1 < len(nodes)
            break
    pages, more = await asyncio.to_thread(album.paginate)
    return Converted(total, album.kept(pages), cut or more or unread, pictures.problems, album=album, pages=pages)
