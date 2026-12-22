"""图片处理:取得 PB 的图片、按文件头识别格式、读尺寸、超限压缩。

图片有三种来源:``base64://``(Overflow 默认)、``http(s)://``(带 SSRF 防护的下载)、``file:///``(Overflow 装了
LocalFileService 等本地文件服务时,图片先存成本机文件再传路径;PB 与 ElainaBot 同机部署,所以能直接读)。
本地文件只读允许的目录:LocalFileService 的默认临时目录、PB 自己的 cache/ 与 images/(按目录名识别,与 Mirai Console
装在哪里无关),以及配置里额外填写的目录;其他路径一律拒绝 —— PB 的用户程序能让 PB 上传本机任意图片文件。

送审的图片与发出去的图片必须是同一份字节:这里产出的 ``Image`` 既用于审核(data URL),审核通过后也原样上传图床。
动图(GIF、WebP、APNG)按约定暂不支持(只审第一帧就能把违规内容藏在后面的帧里),单帧 GIF 转成 PNG 照常处理。
转发消息排成长图时只用得到静态画面,动图取第一帧(``still``)。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import ipaddress
import os
import socket
from dataclasses import dataclass, field
from pathlib import PurePath
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

from PIL import Image as PILImage

MAGIC = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'),
    (b'BM', 'image/bmp'),
)
EXT = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp', 'image/bmp': 'bmp'}

_DOWNLOAD_TIMEOUT = 15.0
_DOWNLOAD_MAX = 30 * 1024 * 1024
_MAX_REDIRECTS = 3
_MAX_PIXELS = 40_000_000        # 排进长图的单张图片最多的像素数,避免几张超大图占满内存
_PLAIN_MODES = ('1', 'L', 'P', 'RGB', 'CMYK')

# 默认允许读取的本地目录(按路径末尾的目录名识别):LocalFileService 的默认临时目录,PB 的临时文件与保存的图片
TRUSTED_DIR_TAILS: tuple[tuple[str, ...], ...] = (
    ('data', 'top.mrxiaom.overflow-local-file-service'),
    ('data', 'site.tiedan.mirai-compiler-framework', 'cache'),
    ('data', 'site.tiedan.mirai-compiler-framework', 'images'),
)


class ImageError(Exception):
    """kind: failed 解码或下载失败 / too_large 压缩后仍超限 / gif 动图。"""

    def __init__(self, kind: str, message: str = ''):
        super().__init__(message or kind)
        self.kind = kind


@dataclass
class Image:
    data: bytes
    mime: str
    width: int = 0
    height: int = 0
    sha: str = field(default='')

    def __post_init__(self):
        if not self.sha:
            self.sha = hashlib.sha256(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def ext(self) -> str:
        return EXT.get(self.mime, 'bin')

    def data_url(self) -> str:
        return f'data:{self.mime};base64,{base64.b64encode(self.data).decode()}'


def sniff(data: bytes) -> str:
    """按文件头识别图片格式;不认识返回空串。"""
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    for magic, mime in MAGIC:
        if data.startswith(magic):
            return mime
    return ''


def _open(data: bytes) -> PILImage.Image:
    try:
        img = PILImage.open(io.BytesIO(data))
        img.load()
        return img
    except Exception as e:      # 含 DecompressionBombError
        raise ImageError('failed', f'无法解码图片：{type(e).__name__}') from e


def _animated(img: PILImage.Image, mime: str) -> bool:
    """GIF、WebP 与 PNG 都可能是动图;多帧的 JPEG 是相机附带的预览图,不算。"""
    return mime in ('image/gif', 'image/webp', 'image/png') and (getattr(img, 'n_frames', 1) or 1) > 1


def prepare(data: bytes) -> Image:
    """识别格式、拒绝动图、单帧 GIF 与 BMP 转 PNG,读出尺寸。"""
    mime = sniff(data)
    if not mime:
        raise ImageError('failed', '不是支持的图片格式')
    img = _open(data)
    if _animated(img, mime):
        raise ImageError('gif', '动图尚未支持')
    if mime in ('image/gif', 'image/bmp'):
        out = io.BytesIO()
        img.convert('RGBA' if 'A' in img.getbands() or img.mode == 'P' else 'RGB').save(out, 'PNG', optimize=True)
        data, mime = out.getvalue(), 'image/png'
    return Image(data, mime, img.width, img.height)


def still(data: bytes) -> tuple[Image, bool]:
    """排进长图用的静态图:动图取第一帧,透明部分铺成白底,其余保持原样;返回 (图片, 是否动图)。

    透明图在不同底色上看到的内容不一样,所以先铺好底色,让送审的与画到图上的是同一个画面。
    """
    mime = sniff(data)
    if not mime:
        raise ImageError('failed', '不是支持的图片格式')
    try:
        img = PILImage.open(io.BytesIO(data))
        if img.width * img.height > _MAX_PIXELS:
            raise ImageError('too_large', f'图片尺寸过大：{img.width}×{img.height}')
        animated = _animated(img, mime)
        img.seek(0)
        img.load()
        clear = 'A' in img.getbands() or 'transparency' in img.info
        if not (animated or clear or mime in ('image/gif', 'image/bmp')) and img.mode in _PLAIN_MODES:
            return Image(data, mime, img.width, img.height), False
        if clear:
            layer = img.convert('RGBA')
            flat = PILImage.new('RGB', img.size, 'white')
            flat.paste(layer, mask=layer.getchannel('A'))
        else:
            flat = img.convert('RGB')
        out = io.BytesIO()
        flat.save(out, 'PNG')
    except ImageError:
        raise
    except Exception as e:
        raise ImageError('failed', f'无法解码图片：{type(e).__name__}') from e
    return Image(out.getvalue(), 'image/png', img.width, img.height), animated


def _encode(img: PILImage.Image, keep_alpha: bool, quality: int) -> tuple[bytes, str]:
    out = io.BytesIO()
    if keep_alpha:
        img.save(out, 'PNG', optimize=True)
        return out.getvalue(), 'image/png'
    img.convert('RGB').save(out, 'JPEG', quality=quality, optimize=True)
    return out.getvalue(), 'image/jpeg'


def compress(image: Image, limit: int) -> Image:
    """压到 limit 字节以内:先按原格式重新编码,再逐步缩小尺寸;做不到就抛 too_large。"""
    if image.size <= limit:
        return image
    img = _open(image.data)
    keep_alpha = image.mime == 'image/png' and ('A' in img.getbands() or img.mode == 'P')
    w, h = img.size
    for scale, quality in ((1.0, 85), (0.85, 80), (0.7, 75), (0.55, 70), (0.4, 65), (0.3, 60), (0.2, 60)):
        cur = img if scale == 1.0 else img.resize((max(1, int(w * scale)), max(1, int(h * scale))), PILImage.LANCZOS)
        data, mime = _encode(cur, keep_alpha, quality)
        if len(data) <= limit:
            return Image(data, mime, cur.width, cur.height)
        if keep_alpha and scale <= 0.55:
            keep_alpha = False      # 透明 PNG 缩到一半还压不下来,改成 JPEG 再试
    raise ImageError('too_large', '图片压缩后仍超过上限')


def fit_total(images: list[Image], single_limit: int, total_limit: int) -> list[Image]:
    """单张与合计都压到上限以内(合计超限时先压最大的那张)。"""
    images = [compress(img, single_limit) for img in images]
    for _ in range(len(images) * 4):
        total = sum(img.size for img in images)
        if total <= total_limit:
            return images
        i = max(range(len(images)), key=lambda k: images[k].size)
        target = max(64 * 1024, images[i].size - (total - total_limit))
        if target >= images[i].size:
            break
        images[i] = compress(images[i], target)
    if sum(img.size for img in images) > total_limit:
        raise ImageError('too_large', '图片合计超过上限')
    return images


def markdown_image(url: str, image: Image) -> str:
    """官方 Markdown 的图片写法,尺寸写进描述里。"""
    return f'![#{image.width}px #{image.height}px]({url})'


# ──────── 取得图片字节 ──────────────────────────────────────────────────

def _is_public_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


async def _resolve_public(host: str, port: int) -> bool:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(_is_public_ip(a) for a in addrs)


async def check_url(url: str) -> bool:
    """只允许 http(s),主机名解析出的全部地址都必须是公网地址(禁止内网、回环、链路本地等)。"""
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return False
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    return await _resolve_public(parts.hostname, port)


async def download(url: str) -> bytes:
    """下载链接里的图片:每一跳都做地址检查,手动跟随重定向,限制大小与超时。"""
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=_DOWNLOAD_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for _ in range(_MAX_REDIRECTS + 1):
            if not await check_url(url):
                raise ImageError('failed', '图片地址不允许访问')
            async with session.get(url, allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308) and resp.headers.get('Location'):
                    url = urljoin(url, resp.headers['Location'])
                    continue
                if resp.status != 200:
                    raise ImageError('failed', f'下载图片失败：HTTP {resp.status}')
                buf = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    buf += chunk
                    if len(buf) > _DOWNLOAD_MAX:
                        raise ImageError('failed', '图片太大，放弃下载')
                return bytes(buf)
    raise ImageError('failed', '图片地址重定向次数过多')


def local_path(url: str) -> str:
    """file:/// 链接 → 本机路径(LocalFileService 的路径不做百分号编码,也兼容编码过的)。"""
    parts = urlsplit(url)
    if parts.netloc not in ('', 'localhost'):
        raise ImageError('failed', '不读取其他主机上的 file 链接')
    return url2pathname(parts.path)


def _under_tail(parts: tuple[str, ...], tail: tuple[str, ...]) -> bool:
    n = len(tail)
    # 目录名序列必须出现在文件所在的目录链里,文件名本身不算
    return any(tuple(parts[i:i + n]) == tail for i in range(len(parts) - n))


def local_allowed(path: str, extra_dirs=()) -> bool:
    """解析符号链接与 .. 之后,文件必须位于允许的目录之内。"""
    real = os.path.realpath(path)
    parts = PurePath(real).parts
    if any(_under_tail(parts, tail) for tail in TRUSTED_DIR_TAILS):
        return True
    for d in extra_dirs or ():
        root = os.path.realpath(d)
        try:
            if real != root and os.path.commonpath([real, root]) == root:
                return True
        except ValueError:          # Windows 上不同盘符
            continue
    return False


def _read_file(path: str) -> bytes:
    with open(path, 'rb') as f:
        return f.read(_DOWNLOAD_MAX + 1)


async def read_local(url: str, extra_dirs=()) -> bytes:
    path = local_path(url)
    if not local_allowed(path, extra_dirs):
        raise ImageError('failed', f'本地图片不在允许读取的目录里：{path}')
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        raise ImageError('failed', f'本地图片文件不存在（PB 上传后会删除临时文件，见 README 的 LocalFileService 说明）：{path}')
    data = await asyncio.to_thread(_read_file, real)
    if len(data) > _DOWNLOAD_MAX:
        raise ImageError('failed', '本地图片太大')
    return data


def describe(file: str) -> str:
    """图片来源的简短说明(日志与出站记录用,不含图片内容)。"""
    file = (file or '').strip()
    if file.startswith('base64://'):
        return f'base64（约 {len(file) * 3 // 4 // 1024} KB）'
    if file.startswith(('http://', 'https://')):
        parts = urlsplit(file)
        return f'{parts.scheme}://{parts.hostname or ""}/…'
    if file.startswith('file:'):
        return file[:300]
    return f'未知来源（{file[:40]}）' if file else '空的图片来源'


async def load(file: str, local_dirs=()) -> bytes:
    """OneBot image 段的 file / url:支持 base64://、http(s):// 与允许目录里的 file:///。"""
    file = (file or '').strip()
    if file.startswith('base64://'):
        try:
            return base64.b64decode(file[9:], validate=False)
        except Exception as e:
            raise ImageError('failed', 'base64 图片解码失败') from e
    if file.startswith(('http://', 'https://')):
        return await download(file)
    if file.startswith('file:'):
        return await read_local(file, local_dirs)
    raise ImageError('failed', '不支持的图片来源')
