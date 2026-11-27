#!/usr/bin/env python3
"""回声 logo 生成器（矢量 + 蒙版 + favicon）。

几何在 256x256 画布上定义：
- 人物（头 / 长袍 / 手臂 / 手）在右侧站立，手臂自左肩向左下探出。
- 影子从脚下向左后方斜向拉长，与人的竖直轴成钝角；带人形轮廓（头 / 肩 / 袍摆）。
- 地线只在脚下短短一段，用来把人「放」在地上，不与影子连成一片。

输出：logo-mark.svg（矢量源）、logo-mask.png（256 alpha 蒙版）、logo.png（128 favicon）。
用法：python3 tools/make_logo.py  （在仓库根目录运行）
"""
from __future__ import annotations

import math
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.normpath(os.path.join(HERE, "..", "frontend", "assets"))

S = 256          # 设计画布
SS = 4           # 超采样倍数
R = S * SS       # 栅格尺寸


# ---------------------------------------------------------------- 几何工具
def _cr(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return (
        0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
        0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
    )


def catmull(pts, seg=28):
    p = [pts[0]] + list(pts) + [pts[-1]]
    out = []
    for i in range(1, len(p) - 2):
        for k in range(seg):
            out.append(_cr(p[i - 1], p[i], p[i + 1], p[i + 2], k / seg))
    out.append(pts[-1])
    return out


def closed(pts, seg=28):
    p = [pts[-1]] + list(pts) + [pts[0], pts[1]]
    out = []
    for i in range(1, len(p) - 2):
        for k in range(seg):
            out.append(_cr(p[i - 1], p[i], p[i + 1], p[i + 2], k / seg))
    return out


def lw(widths, frac):
    if len(widths) == 1:
        return widths[0]
    x = frac * (len(widths) - 1)
    i = min(int(x), len(widths) - 2)
    f = x - i
    return widths[i] * (1 - f) + widths[i + 1] * f


def resample(dense, step=0.4):
    out = [dense[0]]
    acc = 0.0
    for a, b in zip(dense, dense[1:]):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        acc += d
        while acc >= step:
            t = 1 - (acc - step) / d if d else 0
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            acc -= step
    out.append(dense[-1])
    return out


def ell(cx, cy, rx, ry, rot=0.0):
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    return [(cx + rx * math.cos(t) * ca - ry * math.sin(t) * sa,
             cy + rx * math.cos(t) * sa + ry * math.sin(t) * ca)
            for t in [k * 2 * math.pi / 72 for k in range(72)]]


# ---------------------------------------------------------------- 笔画：沿中心线盖圆盘
def stamp(draw, pts, widths, fill):
    pts = resample(catmull(pts))
    n = len(pts) - 1
    for i, (x, y) in enumerate(pts):
        r = lw(widths, i / n) / 2 * SS
        draw.ellipse([x * SS - r, y * SS - r, x * SS + r, y * SS + r], fill=fill)


def poly(draw, pts, fill):
    draw.polygon([(x * SS, y * SS) for x, y in pts], fill=fill)


# ---------------------------------------------------------------- 构图
# 人物：站在右侧，完整人形：头 / 长袍 / 两条手臂（一只向左下抬起探向影子，一只自然下垂）/ 两只手。
HEAD = (176, 50, 15, 17.5, -8)                       # cx, cy, rx, ry, rot
ROBE = [(170, 72), (162, 80), (158, 98), (156, 124), (154, 150), (150, 182), (142, 214),
        (156, 219), (178, 220), (198, 218), (212, 212), (208, 186), (206, 160), (204, 134),
        (202, 106), (196, 84), (184, 73)]
# 抬起的手臂（左肩 → 左下），手探向影子的头
ARM_UP = [(162, 94), (150, 114), (138, 134), (128, 148), (120, 156)]
ARM_UP_W = [12, 10, 8, 6.5, 5]
HAND_UP = (116, 160, 6.5, 6, -40)
# 自然下垂的手臂（右肩 → 沿袍侧向下），与袍之间留一道细缝
ARM_DOWN = [(202, 92), (210, 118), (215, 142), (216, 160)]
ARM_DOWN_W = [12, 9.5, 8, 6]
HAND_DOWN = (215, 168, 6, 6.5, 5)

# 影子：从脚下向左后方斜向拉长的整块人形（头 → 颈 → 肩 → 手臂 → 袍摆 → 脚），
# 与人的竖轴成钝角；比人略矮、略宽（透视压扁）；影子的头抬向人的手，两者之间留出空隙。
SHADOW = [
    (152, 216),                                                                  # 脚 / 袍摆末端（人的脚下）
    (138, 226), (120, 232), (102, 234), (88, 231), (78, 226), (72, 220),       # 袍摆下缘 → 臂根
    (64, 216), (56, 214), (52, 208),                                            # 影子的手（左下）
    (42, 204), (34, 198), (28, 188), (28, 176), (32, 164), (40, 154),          # 头顶（左上，加大）
    (50, 146), (62, 144), (72, 150),                                            # 后脑 → 颈（收细）
    (76, 160), (76, 172),                                                       # 颈 → 肩
    (86, 182), (100, 190), (116, 200), (132, 208), (142, 212),                 # 肩 → 背 → 脚
]

# 地线：只在脚下短短一段，避免与影子糊在一起。
GROUND = [(128, 222), (156, 222), (186, 221), (214, 222)]
GROUND_W = [2, 5, 5, 2]


def render_mask(size):
    im = Image.new("L", (R, R), 0)
    d = ImageDraw.Draw(im)
    # 影子
    poly(d, closed(SHADOW), 255)
    # 地线
    stamp(d, GROUND, GROUND_W, 255)
    # 人
    poly(d, closed(ROBE), 255)
    poly(d, ell(*HEAD), 255)
    stamp(d, ARM_UP, ARM_UP_W, 255)
    poly(d, ell(*HAND_UP), 255)
    stamp(d, ARM_DOWN, ARM_DOWN_W, 255)
    poly(d, ell(*HAND_DOWN), 255)
    return im.resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------- SVG 轮廓
def outline(pts, widths):
    """把可变宽笔画转为闭合轮廓：左右偏移 + 圆弧端帽。"""
    dense = resample(catmull(pts), 0.6)
    n = len(dense) - 1
    left, right = [], []
    for i, (x, y) in enumerate(dense):
        a = dense[max(i - 1, 0)]
        b = dense[min(i + 1, n)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy) or 1
        nx, ny = -dy / L, dx / L
        r = lw(widths, i / n) / 2
        left.append((x + nx * r, y + ny * r))
        right.append((x - nx * r, y - ny * r))
    path = left + cap(dense[-1], left[-1], right[0]) + right[::-1] + cap(dense[0], right[-1], left[0])
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in path) + " Z"


def cap(center, a, b, steps=10):
    a0 = math.atan2(a[1] - center[1], a[0] - center[0])
    a1 = math.atan2(b[1] - center[1], b[0] - center[0])
    while a1 < a0:
        a1 += 2 * math.pi
    r = math.hypot(a[0] - center[0], a[1] - center[1])
    return [(center[0] + r * math.cos(a0 + (a1 - a0) * k / steps),
             center[1] + r * math.sin(a0 + (a1 - a0) * k / steps)) for k in range(steps + 1)]


def path_of(pts):
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in closed(pts)) + " Z"


def write_svg(path):
    parts = []
    parts.append(f'    <path d="{path_of(SHADOW)}"/>')
    parts.append(f'    <path d="{outline(GROUND, GROUND_W)}"/>')
    parts.append(f'    <path d="{path_of(ROBE)}"/>')
    parts.append(f'    <path d="{path_of(ell(*HEAD))}"/>')
    parts.append(f'    <path d="{outline(ARM_UP, ARM_UP_W)}"/>')
    parts.append(f'    <path d="{path_of(ell(*HAND_UP))}"/>')
    parts.append(f'    <path d="{outline(ARM_DOWN, ARM_DOWN_W)}"/>')
    parts.append(f'    <path d="{path_of(ell(*HAND_DOWN))}"/>')
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">\n'
        "  <!-- 回声 logo 源：人物站立，手臂向左下探出；影子自脚下向左后方斜向拉长，与人的竖轴成钝角。\n"
        "       填充形状 = 剪影；可变宽笔画 = 笔触。PNG（logo-mask.png / logo.png）由同一几何栅格化。 -->\n"
        '  <g fill="#000">\n' + "\n".join(parts) + "\n  </g>\n</svg>\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


def write_pngs():
    m = render_mask(256)
    rgba = Image.new("RGBA", (256, 256), (44, 94, 61, 0))
    rgba.putalpha(m)
    rgba.save(os.path.join(ASSETS, "logo-mask.png"), optimize=True)
    # favicon：128，墨绿
    m128 = render_mask(128)
    fav = Image.new("RGBA", (128, 128), (44, 94, 61, 0))
    fav.putalpha(m128)
    fav.save(os.path.join(ASSETS, "logo.png"), optimize=True)


def preview():
    m = render_mask(512)
    bg = Image.new("RGBA", (512, 512), (244, 241, 232, 255))
    ink = Image.new("RGBA", (512, 512), (44, 94, 61, 255))
    out = Image.composite(ink, bg, m)
    out.save(os.path.join(ASSETS, "_preview-logo.png"))
    # 42px 预览（放大 8 倍看清晰度）
    m42 = render_mask(42)
    small = Image.composite(Image.new("RGBA", (42, 42), (44, 94, 61, 255)),
                            Image.new("RGBA", (42, 42), (244, 241, 232, 255)), m42)
    small.resize((336, 336), Image.NEAREST).save(os.path.join(ASSETS, "_preview-logo-42.png"))


if __name__ == "__main__":
    os.makedirs(ASSETS, exist_ok=True)
    write_svg(os.path.join(ASSETS, "logo-mark.svg"))
    write_pngs()
    preview()
    print("ok:", ASSETS)
