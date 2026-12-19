"""图片处理:解码 PB 的图片、按文件头识别格式、读尺寸、超限压缩,以及带 SSRF 防护的下载。

送审的图片与发出去的图片必须是同一份字节:这里产出的 ``Image`` 既用于审核(data URL),审核通过后也原样上传图床。
GIF 动图按约定暂不支持(只审第一帧就能把违规内容藏在后面的帧里),单帧 GIF 转成 PNG 照常处理。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import ipaddress
import socket
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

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


def prepare(data: bytes) -> Image:
    """识别格式、拒绝动图、单帧 GIF 与 BMP 转 PNG,读出尺寸。"""
    mime = sniff(data)
    if not mime:
        raise ImageError('failed', '不是支持的图片格式')
    img = _open(data)
    frames = getattr(img, 'n_frames', 1) or 1
    if mime == 'image/gif' and frames > 1:
        raise ImageError('gif', '动图尚未支持')
    if frames > 1 and mime == 'image/webp':
        raise ImageError('gif', '动图尚未支持')
    if mime in ('image/gif', 'image/bmp'):
        out = io.BytesIO()
        img.convert('RGBA' if 'A' in img.getbands() or img.mode == 'P' else 'RGB').save(out, 'PNG', optimize=True)
        data, mime = out.getvalue(), 'image/png'
    return Image(data, mime, img.width, img.height)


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


async def load(file: str) -> bytes:
    """OneBot image 段的 file / url:支持 base64:// 与 http(s)://;本地文件一律不读。"""
    file = (file or '').strip()
    if file.startswith('base64://'):
        try:
            return base64.b64decode(file[9:], validate=False)
        except Exception as e:
            raise ImageError('failed', 'base64 图片解码失败') from e
    if file.startswith(('http://', 'https://')):
        return await download(file)
    raise ImageError('failed', '不支持的图片来源')
