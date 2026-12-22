"""图片处理:格式识别、动图拒绝与取第一帧、透明底、压缩、合计上限、地址检查。"""

import base64
import io
import os

import pytest
from PIL import Image

from conftest import tiny_png


def _frames(frames: int, fmt: str) -> bytes:
    imgs = [Image.new('RGB', (8, 8), ((60 * i) % 256, 0, 0)) for i in range(frames)]
    out = io.BytesIO()
    imgs[0].save(out, fmt, save_all=frames > 1, append_images=imgs[1:])
    return out.getvalue()


def _gif(frames: int) -> bytes:
    return _frames(frames, 'GIF')


def test_sniff_formats(env):
    media = env.m('outbound.media')
    assert media.sniff(tiny_png()) == 'image/png'
    out = io.BytesIO()
    Image.new('RGB', (4, 4)).save(out, 'JPEG')
    assert media.sniff(out.getvalue()) == 'image/jpeg'
    out = io.BytesIO()
    Image.new('RGB', (4, 4)).save(out, 'WEBP')
    assert media.sniff(out.getvalue()) == 'image/webp'
    assert media.sniff(b'hello') == ''


def test_prepare_rejects_animated_gif_and_converts_static(env):
    media = env.m('outbound.media')
    with pytest.raises(media.ImageError) as e:
        media.prepare(_gif(3))
    assert e.value.kind == 'gif'
    img = media.prepare(_gif(1))
    assert img.mime == 'image/png' and (img.width, img.height) == (8, 8)
    with pytest.raises(media.ImageError):
        media.prepare(b'not an image')


@pytest.mark.parametrize('fmt', ['GIF', 'PNG', 'WEBP'])
def test_animated_images_are_rejected_or_reduced_to_first_frame(env, fmt):
    media = env.m('outbound.media')
    data = _frames(3, fmt)
    with pytest.raises(media.ImageError) as e:
        media.prepare(data)
    assert e.value.kind == 'gif'
    img, animated = media.still(data)
    assert animated and img.mime == 'image/png'
    shown = Image.open(io.BytesIO(img.data))
    assert getattr(shown, 'n_frames', 1) == 1 and max(shown.convert('RGB').getpixel((4, 4))) < 10, '第一帧是黑色'


def test_still_flattens_transparency_and_keeps_opaque_bytes(env):
    media = env.m('outbound.media')
    clear = Image.new('RGBA', (10, 10), (0, 0, 0, 0))
    clear.putpixel((3, 3), (255, 0, 0, 255))
    out = io.BytesIO()
    clear.save(out, 'PNG')
    img, animated = media.still(out.getvalue())
    shown = Image.open(io.BytesIO(img.data))
    assert not animated and shown.mode == 'RGB' and shown.getpixel((0, 0)) == (255, 255, 255) and shown.getpixel((3, 3)) == (255, 0, 0)
    assert media.still(tiny_png())[0].data == tiny_png()
    with pytest.raises(media.ImageError):
        media.still(b'not an image')


def test_still_refuses_huge_dimensions(env, monkeypatch):
    media = env.m('outbound.media')
    monkeypatch.setattr(media, '_MAX_PIXELS', 50)
    with pytest.raises(media.ImageError) as e:
        media.still(tiny_png())
    assert e.value.kind == 'too_large'


def test_compress_and_fit_total(env):
    media = env.m('outbound.media')
    noisy = Image.frombytes('RGB', (600, 600), os.urandom(600 * 600 * 3))
    out = io.BytesIO()
    noisy.save(out, 'PNG')
    big = media.prepare(out.getvalue())
    assert big.size > 500_000
    small = media.compress(big, 200_000)
    assert small.size <= 200_000 and small.mime == 'image/jpeg'
    imgs = media.fit_total([big, big], 400_000, 500_000)
    assert sum(i.size for i in imgs) <= 500_000
    with pytest.raises(media.ImageError) as e:
        media.compress(big, 100)
    assert e.value.kind == 'too_large'


async def test_load_supports_base64_and_refuses_local_files(env):
    media = env.m('outbound.media')
    data = tiny_png()
    assert await media.load('base64://' + base64.b64encode(data).decode()) == data
    for bad in ('file:///etc/passwd', '/etc/passwd', 'C:\\x.png'):
        with pytest.raises(media.ImageError):
            await media.load(bad)


@pytest.mark.parametrize('url', ['http://127.0.0.1/x.png', 'http://10.0.0.8/x', 'http://192.168.1.1/a', 'http://[::1]/x',
                                 'http://169.254.169.254/latest', 'ftp://1.1.1.1/x', 'http://0.0.0.0/'])
async def test_check_url_blocks_internal_addresses(env, url):
    assert await env.m('outbound.media').check_url(url) is False


async def test_check_url_allows_public_ip_literal(env):
    assert await env.m('outbound.media').check_url('https://1.1.1.1/x.png') is True


def test_markdown_image_syntax(env):
    media = env.m('outbound.media')
    img = media.prepare(tiny_png(size=(20, 10)))
    assert media.markdown_image('https://img/x.png', img) == '![#20px #10px](https://img/x.png)'


def _file_url(path) -> str:
    return 'file:///' + str(path).replace('\\', '/').lstrip('/')


def _put(path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


async def test_load_reads_local_files_from_trusted_dirs(env, tmp_path):
    media = env.m('outbound.media')
    png = tiny_png()
    lfs = _put(tmp_path / 'mcl' / 'data' / 'top.mrxiaom.overflow-local-file-service' / 'a.png', png)
    cache = _put(tmp_path / 'mcl' / 'data' / 'site.tiedan.mirai-compiler-framework' / 'cache' / 'markdown_1.png', png)
    assert await media.load(_file_url(lfs)) == png
    assert await media.load(_file_url(cache)) == png
    dotted = str(tmp_path / 'mcl') + '/./data/top.mrxiaom.overflow-local-file-service/a.png'
    assert await media.load(_file_url(dotted)) == png, 'LocalFileService 的路径里带 /./ 也能读'


async def test_load_rejects_local_files_elsewhere(env, tmp_path):
    media = env.m('outbound.media')
    outside = _put(tmp_path / 'other' / 'b.png', tiny_png())
    with pytest.raises(media.ImageError) as e:
        await media.load(_file_url(outside))
    assert '不在允许读取的目录' in str(e.value)
    assert await media.load(_file_url(outside), [str(tmp_path / 'other')]) == outside.read_bytes(), '配置里的目录允许读取'
    missing = tmp_path / 'mcl' / 'data' / 'top.mrxiaom.overflow-local-file-service' / 'gone.png'
    with pytest.raises(media.ImageError) as e:
        await media.load(_file_url(missing))
    assert '不存在' in str(e.value)
    with pytest.raises(media.ImageError):
        await media.load('file://otherhost/x.png')


async def test_symlink_cannot_escape_trusted_dir(env, tmp_path):
    media = env.m('outbound.media')
    secret = _put(tmp_path / 'secret.png', tiny_png())
    link = tmp_path / 'mcl' / 'data' / 'top.mrxiaom.overflow-local-file-service' / 'link.png'
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(secret, link)
    except (OSError, NotImplementedError):
        pytest.skip('不支持符号链接')
    with pytest.raises(media.ImageError) as e:
        await media.load(_file_url(link))
    assert '不在允许读取的目录' in str(e.value)


def test_describe_sources(env):
    media = env.m('outbound.media')
    assert media.describe('base64://' + 'A' * 4096).startswith('base64（约 3 KB')
    assert media.describe('https://img.example.com/a/b.png?x=1') == 'https://img.example.com/…'
    assert media.describe('file:///data/x.png') == 'file:///data/x.png'
    assert media.describe('') == '空的图片来源'
