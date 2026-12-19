"""图片处理:格式识别、动图拒绝、压缩、合计上限、地址检查。"""

import base64
import io
import os

import pytest
from PIL import Image

from conftest import tiny_png


def _gif(frames: int) -> bytes:
    imgs = [Image.new('RGB', (8, 8), ((60 * i) % 256, 0, 0)) for i in range(frames)]
    out = io.BytesIO()
    imgs[0].save(out, 'GIF', save_all=frames > 1, append_images=imgs[1:])
    return out.getvalue()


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
