"""项目图标生成脚本:按参考图(344×344)量出的几何,输出清晰的 1024 PNG 与矢量 SVG(开发用,不参与插件运行)。

图形:白底上一张深灰色、右上角斜切的文件,中间一个白色的「>」(上下对称,右端平头)。
用作 README 顶部的图标,也可以当官方机器人的头像(QQ 裁成圆形时图形都在圆内)。

用法: python tools/make_logo.py [输出目录]  (需要 Pillow;默认写到 docs/images/)
"""

from __future__ import annotations

import os
import sys

from PIL import Image, ImageDraw

REF = 344                     # 参考图边长,下面的坐标都按它量
N = 1024
SS = 4
BG = '#FFFFFF'
DOC = '#414042'
MARK = '#FFFFFF'

DOC_PTS = [(89, 60), (208, 60), (258, 115), (258, 286), (89, 286)]
CHEVRON_PTS = [(136, 126), (210, 166), (210, 190), (136, 230), (136, 198), (171.5, 178.5), (136, 159)]


def scaled(pts, k):
    return [(round(x * k, 2), round(y * k, 2)) for x, y in pts]


def svg() -> str:
    k = N / REF
    poly = lambda pts, fill: '<polygon points="{}" fill="{}"/>'.format(  # noqa: E731
        ' '.join(f'{x},{y}' for x, y in scaled(pts, k)), fill)
    return '\n'.join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {N} {N}" width="{N}" height="{N}">',
        f'<rect width="{N}" height="{N}" fill="{BG}"/>',
        poly(DOC_PTS, DOC),
        poly(CHEVRON_PTS, MARK),
        '</svg>',
    ]) + '\n'


def png(size: int) -> Image.Image:
    k = size * SS / REF
    img = Image.new('RGB', (size * SS, size * SS), BG)
    d = ImageDraw.Draw(img)
    d.polygon(scaled(DOC_PTS, k), fill=DOC)
    d.polygon(scaled(CHEVRON_PTS, k), fill=MARK)
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(repo, 'docs', 'images')
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, 'logo.svg'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(svg())
    png(N).save(os.path.join(out, 'logo.png'), optimize=True)
    print('written to', out)


if __name__ == '__main__':
    main()
