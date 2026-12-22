"""长图排版(Pillow):把转发消息的各条内容画成手机上好读的长图。

只管排版与绘制,不联网、不审核。顺序是 add(逐条折行、量图片)→ paginate(分页)→ kept(会画出来的内容,交给审核)
→ render(审核通过后绘制):

  · 一条放不下才整条换到下一张,比一整张还高才断开;图片不切开,图前的短标题跟着图走
  · 张数不变的前提下尽量压低每张的高度,让各张高度接近
  · 画到图上的内容除页码与省略号外都出自 kept();不可见字符与文字方向控制符在折行前就去掉,
    审核看到的文字与图上显示的一致
  · 中文用系统字体,优先等宽(PB 的输出常用空格对齐);彩色表情与主字体缺的符号换用别的字体
"""

from __future__ import annotations

import io
import math
import os
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image as PILImage
from PIL import ImageChops, ImageDraw, ImageFont, ImageOps

from . import media

WIDTH = 1200
MARGIN = 24                     # 页边距
PAD = 24                        # 卡片内边距
GAP = 22                        # 卡片之间的间距
INNER = WIDTH - 2 * (MARGIN + PAD)
TEXT, TEXT_LINE = 36, 54        # 正文的字号与行高;整张图在手机上按屏幕宽度缩小显示,再小就看不清
TITLE, TITLE_LINE, TITLE_MAX = 38, 56, 3
NAME, NAME_LINE = 24, 40
FOOT = 32                       # 分成多张时页码占的高度
IMAGE_GAP = 8                   # 图片上下的留白
_MAX_ZOOM = 2.0                 # 小图最多放大几倍
_CAPTION_LINES = 6              # 图前不超过这么多行的文字算图的标题
_LATE_START = 0.55              # 比一整张还高的条目,当前这张已用超过这个比例就换一张再开始
_MAX_UNITS = 200                # 一行最多的字符数(组合字符没有宽度,只按宽度折行会排成一行)
_STRIP = 256

BACKGROUND, CARD, INK, FAINT = '#ECEEF1', '#FFFFFF', '#1F2329', '#8A919C'

_CLOSERS = frozenset('，。！？、；：）」』】》…)]}.,;:!?')      # 不放在行首的标点
_SOFT = frozenset(' ,;/&?=-')                                  # 西文里可以折行的位置(在这些字符之后)


# ──────── 文字整理 ──────────────────────────────────────────────────────

_NEWLINE_RE = re.compile('\r\n?|[\x85\u2028\u2029]')
_LEADING_BLANK_RE = re.compile(r'\A\s*\n')      # 开头的空行;第一行文字自己的缩进保留
# 控制字符、软连字符、零宽空格、文字方向控制符、标签字符等:画不出来,却会让审核看到的文字与图上显示的不一样
_INVISIBLE_RE = re.compile(
    '[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b\u200e\u200f'
    '\u202a-\u202e\u2060-\u206f\u3164\ufeff\uffa0\ufff0-\ufffb\U000e0000-\U000e0fff]')
# 只在表情里有意义的连接符与变体选择符
_JOINER_RE = re.compile('[\u200c\u200d\ufe00-\ufe0f]')
_SKIN = '[\U0001f3fb-\U0001f3ff]?'
_PICTO = '[\U0001f000-\U0001faff\u203c\u2049\u2122\u2139\u2190-\u21ff\u2300-\u23ff\u2460-\u24ff\u25a0-\u27bf\u2900-\u297f\u2b00-\u2bff\u3030\u303d\u3297\u3299]'
_EMOJI_RE = re.compile(f'((?:[\U0001f1e6-\U0001f1ff]{{2}}|[0-9#*]\ufe0f?\u20e3|{_PICTO}\ufe0f?{_SKIN}(?:\u200d{_PICTO}\ufe0f?{_SKIN})*))')


def clean(text: str) -> str:
    """统一换行、展开制表符,去掉不可见字符与首尾空行。"""
    text = _INVISIBLE_RE.sub('', _NEWLINE_RE.sub('\n', text).expandtabs(4))
    parts = _EMOJI_RE.split(text)
    parts[::2] = [_JOINER_RE.sub('', p) for p in parts[::2]]
    return _LEADING_BLANK_RE.sub('', ''.join(parts)).rstrip()


# ──────── 字体 ──────────────────────────────────────────────────────────

_FONT_DIRS = ('/usr/share/fonts', '/usr/local/share/fonts', '~/.fonts', '~/.local/share/fonts',
              os.path.join(os.environ.get('WINDIR') or 'C:\\Windows', 'Fonts'))
_FONT_EXT = ('.ttf', '.ttc', '.otf')
_CHINESE_FILE_RE = re.compile('cjk|wqy|msyh|simhei|simsun|hansans|sanssc|fallback|sarasa|lxgw|misans|harmony', re.IGNORECASE)
_EXTRA_FILES = ('dejavusans.ttf', 'seguisym.ttf', 'droidsansfallbackfull.ttf')
_EMOJI_FILES = ('notocoloremoji.ttf', 'seguiemj.ttf')
_EMOJI_SIZE = 109               # NotoColorEmoji 是点阵字体,只有这一个字号,画好再缩小
_EMOJI_BOX = 128
_EMOJI_SCALE = 1.15 / _EMOJI_BOX


class Face:
    """一种字体。load 收字号、返回 Pillow 字体对象;按字号缓存,并能判断有没有某个字。"""

    def __init__(self, load: Callable[[int], ImageFont.FreeTypeFont]):
        self.at = lru_cache(16)(load)
        self.has = lru_cache(20000)(self._has)
        self._missing: tuple | None = None      # 缺字时画出来的样子

    def _shape(self, ch: str) -> tuple:
        mask = self.at(TEXT).getmask(ch)
        return mask.size, bytes(mask)

    def _has(self, ch: str) -> bool:
        if self._missing is None:
            self._missing = self._shape('\U0010ffff')
        return ch.isspace() or self._shape(ch) != self._missing


class Fonts:
    """一组字体:主字体缺的表情用彩色表情字体,缺的其他符号依次试备用字体。"""

    def __init__(self, main: Face, extra: Iterable[Face] = (), emoji: Face | None = None, name: str = ''):
        self.main, self.extra, self.emoji, self.name = main, tuple(extra), emoji, name
        self._face = lru_cache(20000)(self._pick)
        self.width = lru_cache(20000)(self._width)
        self._tile = lru_cache(256)(self._draw_tile)
        self._icon = lru_cache(256)(self._scale_tile)
        self._colored = lru_cache(4096)(self._is_colored)

    def _pick(self, ch: str) -> Face:
        return next((f for f in (self.main, *self.extra) if f.has(ch)), self.main)

    def _draw_tile(self, cluster: str) -> PILImage.Image | None:
        font = self.emoji.at(_EMOJI_SIZE)
        tile = PILImage.new('RGBA', (max(1, math.ceil(font.getlength(cluster))), _EMOJI_BOX))
        ImageDraw.Draw(tile).text((0, 0), cluster, font=font, embedded_color=True)
        return tile if tile.getbbox() else None

    def _scale_tile(self, cluster: str, size: int) -> PILImage.Image:
        tile = self._tile(cluster)
        return tile.resize(tuple(max(1, round(n * size * _EMOJI_SCALE)) for n in tile.size), PILImage.LANCZOS)

    def _is_colored(self, cluster: str) -> bool:
        """带表情变体选择符的,或主字体没有的,在表情字体画得出来时用彩色表情。"""
        if self.emoji is None:
            return False
        wanted = '\ufe0f' in cluster or not all(self.main.has(c) for c in cluster)
        return wanted and self._tile(cluster) is not None

    def units(self, line: str) -> Iterator[tuple[str, bool]]:
        """一行拆成 (片段, 是否彩色表情):表情整体算一个,其余逐字。"""
        for i, part in enumerate(_EMOJI_RE.split(line)):
            if i % 2 and self._colored(part):
                yield part, True
            else:
                yield from ((ch, False) for ch in part)

    def _width(self, unit: str, colored: bool, size: int) -> float:
        if colored:
            return self._tile(unit).width * size * _EMOJI_SCALE
        return self._face(unit).at(size).getlength(unit)

    def wrap(self, text: str, width: float, size: int) -> Iterator[tuple[str, bool]]:
        """折行,逐行给出 (文字, 原文这一行是否到此结束)。行尾标点可以略微超出;西文尽量在空格与标点后断开。"""
        for raw in text.split('\n'):
            units: list[str] = []
            widths: list[float] = []
            total, soft = 0.0, 0
            for unit, colored in self.units(raw):
                w = self.width(unit, colored, size)
                hang = unit in _CLOSERS and total <= width
                if units and (len(units) >= _MAX_UNITS or (total + w > width and not hang)):
                    latin = unit != ' ' and ord(unit[0]) < 0x2e80
                    cut = soft if latin and soft > len(units) * 0.6 else len(units)
                    yield ''.join(units[:cut]), False
                    units, widths = units[cut:], widths[cut:]
                    total, soft = sum(widths), 0
                units.append(unit)
                widths.append(w)
                total += w
                if unit in _SOFT or ord(unit[0]) >= 0x2e80:
                    soft = len(units)
            yield ''.join(units), True

    def draw(self, img: PILImage.Image, x: float, middle: float, line: str, size: int, fill: str, *,
             bold: bool = False) -> None:
        """从 x 开始画一行,middle 是这一行的垂直中线;连续使用同一种字体的字一起画,连写与字距才正确。"""
        runs: list[list] = []
        for unit, colored in self.units(line):
            face = None if colored else self._face(unit)
            if runs and face is not None and runs[-1][0] is face:
                runs[-1][1] += unit
            else:
                runs.append([face, unit])
        pen = ImageDraw.Draw(img)
        up, down = self.main.at(size).getmetrics()
        baseline = middle + (up - down) / 2
        for face, text in runs:
            if face is None:
                icon = self._icon(text, size)
                img.paste(icon, (round(x), round(middle - icon.height / 2)), icon)
                x += self.width(text, True, size)
            else:
                font = face.at(size)
                pen.text((x, baseline), text, font=font, fill=fill, anchor='ls', stroke_width=1 if bold else 0)
                x += font.getlength(text)


def _truetype(path: str, index: int = 0) -> Face:
    return Face(lambda size: ImageFont.truetype(path, size, index=index))


def _chinese_faces(path: str) -> Iterator[tuple[tuple[bool, bool, bool], str, Face]]:
    """字体文件里能显示简体中文的字体:(优先级, 名称, 字体)。"""
    for index in range(16):
        try:
            face = _truetype(path, index)
            if face.has('这') and face.has('龙'):
                family, style = (str(s or '') for s in face.at(TEXT).getname())
                yield ('mono' in family.lower(), 'SC' in family.split(), style in ('Regular', 'Normal', 'Book')), family, face
        except Exception:       # 序号超出文件里的字体个数,或文件损坏、格式不支持
            return


def find_fonts(dirs: Iterable[str] = _FONT_DIRS) -> Fonts | None:
    """在系统字体目录里找字体;一个能显示中文的都没有时返回 None。"""
    files: dict[str, str] = {}
    for root in dirs:
        for folder, _subdirs, names in os.walk(os.path.expanduser(root)):
            for name in names:
                if name.lower().endswith(_FONT_EXT):
                    files.setdefault(name.lower(), os.path.join(folder, name))
    likely = sorted(n for n in files if _CHINESE_FILE_RE.search(n))
    best = None
    for group in (likely, sorted(set(files) - set(likely))):        # 文件名看不出是中文字体的,最后才逐个打开检查
        found = [item for n in group for item in _chinese_faces(files[n])]
        if found:
            best = max(found, key=lambda item: item[0])
            break
    if best is None:
        return None
    emoji = next((_truetype(files[n]) for n in _EMOJI_FILES if n in files), None)
    try:
        if emoji is not None and Fonts(best[2], emoji=emoji)._tile('😀') is None:
            emoji = None
    except Exception:           # Pillow 画不了这种格式的表情字体
        emoji = None
    return Fonts(best[2], [_truetype(files[n]) for n in _EXTRA_FILES if n in files], emoji, best[1])


_fonts: Fonts | None = None


def load_fonts() -> Fonts | None:
    """找到的字体缓存下来;没找到时下次再找,装好字体后不用重新加载插件。"""
    global _fonts
    if _fonts is None:
        _fonts = find_fonts()
    return _fonts


def font_status() -> dict:
    """面板用:当前使用的中文字体与有没有彩色表情字体。"""
    return {'name': _fonts.name if _fonts else '', 'emoji': bool(_fonts and _fonts.emoji)}


# ──────── 排版 ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Note:
    """本插件写在图上的固定说明(prompts.py 里的文字),画成灰色,不送审。"""
    text: str


@dataclass
class Line:
    text: str
    last: bool = True           # 原文这一行到此结束;False 表示后面还有折下来的部分
    note: bool = False
    height: int = TEXT_LINE


@dataclass
class Picture:
    image: media.Image
    crop: int                   # 去掉底部空白之后用到的原图高度
    width: int                  # 画出来的宽高
    drawn: int

    @property
    def height(self) -> int:
        return self.drawn + 2 * IMAGE_GAP


@dataclass
class Entry:
    name: str
    items: list = field(default_factory=list)       # Line / Picture
    needs: list = field(default_factory=list)       # 每一项连同必须跟它在同一张上的后续内容一共多高
    height: int = 0


@dataclass
class Card:
    """一条内容落在某一张上的部分。"""
    name: str
    top: int
    begins: bool                # False 表示接着上一张的内容
    items: list = field(default_factory=list)       # (纵坐标, Line / Picture)
    bottom: int = 0


@dataclass
class Page:
    cards: list = field(default_factory=list)
    height: int = 0


def _decode(image: media.Image) -> PILImage.Image:
    img = PILImage.open(io.BytesIO(image.data))
    ImageOps.exif_transpose(img, in_place=True)
    return img if img.mode == 'RGB' else img.convert('RGB')


def _content_height(img: PILImage.Image) -> int:
    """底部整片同色的空白只留一点(PB 的 Markdown 图常带着一截空白);整张同色的图原样保留。"""
    corner = img.getpixel((img.width - 1, img.height - 1))
    for bottom in range(img.height, 0, -_STRIP):        # 从下往上一条一条比较,不用为大图再开一份同样大的画布
        top = max(0, bottom - _STRIP)
        strip = img.crop((0, top, img.width, bottom))
        box = ImageChops.difference(strip, PILImage.new('RGB', strip.size, corner)).getbbox()
        if box:
            return min(img.height, top + box[3] + PAD)
    return img.height


def _join(lines: Iterable[Line]) -> str:
    return ''.join(line.text + ('\n' if line.last else '') for line in lines)


class Album:
    """一组长图。page_height 是每张的高度上限,most 是张数上限;named 表示每条都显示名字。"""

    def __init__(self, fonts: Fonts, *, title: str = '', named: bool = False, page_height: int = 8000, most: int = 6):
        self.fonts, self.named, self.page_height, self.most = fonts, named, page_height, most
        self.entries: list[Entry] = []
        self.title: list[Line] = []
        for text, last in fonts.wrap(title, WIDTH - 4 * MARGIN, TITLE) if title else ():
            if len(self.title) == TITLE_MAX:
                self.title[-1] = Line(self.title[-1].text, True)
                self._title_cut = True
                break
            self.title.append(Line(text, last))
        else:
            self._title_cut = False
        self._top = MARGIN + (len(self.title) * TITLE_LINE + 10 if self.title else 0)
        self._head = NAME_LINE if named else 0
        self._height = 0

    def _picture(self, image: media.Image, caption: int) -> Picture:
        """图片等比缩放到卡片宽度;连同标题比一整张还高时再缩小,不切开。"""
        img = _decode(image)
        crop = _content_height(img)
        room = (self.page_height - self._top - self._head - 2 * PAD - MARGIN - FOOT - 2 * IMAGE_GAP - caption)
        zoom = min(INNER / img.width, _MAX_ZOOM, max(1, room) / crop)
        return Picture(image, crop, max(1, round(img.width * zoom)), max(1, round(crop * zoom)))

    def add(self, name: str, parts: Iterable) -> bool:
        """加一条内容(parts 是文字、Note 与图片);返回还放不放得下更多内容。"""
        entry = Entry(next((t for t, _ in self.fonts.wrap(name.replace('\n', ' '), INNER, NAME)), '') if self.named else '')
        full = self.page_height * self.most
        caption = 0             # 紧挨在当前位置之前的连续文字行数
        for part in parts:
            if self._height + entry.height > full:
                break
            if isinstance(part, media.Image):
                short = caption if caption <= _CAPTION_LINES else 0
                picture = self._picture(part, short * TEXT_LINE)
                entry.items.append(picture)
                entry.needs.append(picture.height)
                if short:
                    entry.needs[-1 - short] = short * TEXT_LINE + picture.height
                entry.height += picture.height
                caption = 0
                continue
            note = isinstance(part, Note)
            for text, last in self.fonts.wrap(part.text if note else part, INNER, TEXT):
                entry.items.append(Line(text, last, note))
                entry.needs.append(TEXT_LINE)
                entry.height += TEXT_LINE
                caption += 1
                if self._height + entry.height > full:
                    break
        self.entries.append(entry)
        self._height += entry.height
        return self._height <= full

    def _paginate(self, cap: int, most: int) -> tuple[list[Page], bool]:
        """每张最高 cap、最多 most 张;返回 (各张, 是否有内容放不下)。"""
        pages = [Page()]
        y = self._top
        limit = cap - MARGIN - FOOT         # 卡片下沿不能超过这里
        cut = False
        for entry in self.entries:
            total = self._head + entry.height + 2 * PAD
            first = self._head + (entry.needs[0] if entry.needs else 0) + 2 * PAD
            if pages[-1].cards and y + total > limit and (
                    total <= limit - MARGIN or y > cap * _LATE_START or y + first > limit):
                if len(pages) == most:
                    cut = True
                    break
                pages.append(Page())
                y = MARGIN
            card = Card(entry.name, y + self._head, True)
            pages[-1].cards.append(card)
            y = card.top + PAD
            for item, need in zip(entry.items, entry.needs):
                if card.items and y + need + PAD > limit:
                    if len(pages) == most:
                        cut = True
                        break
                    card.bottom = y + PAD
                    pages.append(Page())
                    card = Card(entry.name, MARGIN + self._head, False)
                    pages[-1].cards.append(card)
                    y = card.top + PAD
                card.items.append((y, item))
                y += item.height
            card.bottom = y + PAD
            y = card.bottom + GAP
            if cut:
                break
        for page in pages:
            page.height = page.cards[-1].bottom + MARGIN + (FOOT if len(pages) > 1 else 0)
        return pages, cut

    def paginate(self) -> tuple[list[Page], bool]:
        """分页;全部放得下时在张数不变的前提下找最矮的高度上限,免得最后一张只剩一小截。"""
        pages, cut = self._paginate(self.page_height, self.most)
        if cut or len(pages) == 1:
            return pages, cut
        low, high = sum(p.height for p in pages) // len(pages), self.page_height
        while high - low > 40:
            middle = (low + high) // 2
            trial, more = self._paginate(middle, len(pages))
            if more or any(p.height > middle for p in trial):
                low = middle
            else:
                high, pages = middle, trial
        return pages, False

    def kept(self, pages: list[Page]) -> list:
        """会画出来的内容,按显示顺序:文字(str)、固定说明(Note)、原图(media.Image)。"""
        out: list = [_join(self.title)] if self.title else []
        for page in pages:
            for card in page.cards:
                if card.name and card.begins:
                    out.append(card.name + '\n')
                for _y, item in card.items:
                    if isinstance(item, Picture):
                        out.append(item.image)
                    elif item.note:
                        out.append(Note(item.text))
                    else:
                        out.append(_join([item]))
        return out

    # ──────── 绘制 ──────────────────────────────────────────────────────

    def render(self, pages: list[Page]) -> list[media.Image]:
        return [encode(self._draw(page, i, len(pages))) for i, page in enumerate(pages, 1)]

    def _draw(self, page: Page, number: int, count: int) -> PILImage.Image:
        img = PILImage.new('RGB', (WIDTH, page.height), BACKGROUND)
        pen = ImageDraw.Draw(img)
        if number == 1:
            for i, line in enumerate(self.title):
                text = line.text + ('…' if self._title_cut and i == len(self.title) - 1 else '')
                width = sum(self.fonts.width(u, c, TITLE) for u, c in self.fonts.units(text))
                self.fonts.draw(img, (WIDTH - width) / 2, MARGIN + (i + 0.5) * TITLE_LINE, text, TITLE, INK, bold=True)
        for card in page.cards:
            if card.name:
                self.fonts.draw(img, MARGIN + 8, card.top - NAME_LINE / 2, card.name, NAME, FAINT)
            pen.rounded_rectangle((MARGIN, card.top, WIDTH - MARGIN, card.bottom), 18, fill=CARD)
            for y, item in card.items:
                if isinstance(item, Picture):
                    picture = _decode(item.image)
                    picture = picture.resize((item.width, item.drawn), PILImage.LANCZOS, box=(0, 0, picture.width, item.crop))
                    img.paste(picture, (MARGIN + PAD, y + IMAGE_GAP))
                else:
                    self.fonts.draw(img, MARGIN + PAD, y + TEXT_LINE / 2, item.text, TEXT, FAINT if item.note else INK)
        if count > 1:
            pen.text((WIDTH - MARGIN - 8, page.height - (MARGIN + FOOT) / 2), f'{number} / {count}',
                     font=self.fonts.main.at(NAME), fill=FAINT, anchor='rm')
        return img


def encode(img: PILImage.Image) -> media.Image:
    """文字与图表颜色少,用调色板 PNG;含照片时颜色多,调色板会出现色带,改用 JPEG。"""
    out = io.BytesIO()
    if img.getcolors(4096) is not None:
        img.quantize(256, method=PILImage.Quantize.MAXCOVERAGE, dither=PILImage.Dither.NONE).save(out, 'PNG')
        return media.Image(out.getvalue(), 'image/png', img.width, img.height)
    img.save(out, 'JPEG', quality=90, subsampling=0)
    return media.Image(out.getvalue(), 'image/jpeg', img.width, img.height)
