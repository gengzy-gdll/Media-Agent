#!/usr/bin/env python3
"""回声 logo 生成器 —— 线描版（brush linework）。

设计：背对镜头的人，一只手自然下垂，另一只手向下探；地面上的影子向侧后方拉长，
影子的手恰好与人的手相牵。人物全部用**粗细变化的书法线条**勾勒，不靠实心色块：
袍身是左右两条轮廓线，下摆向外飘，领口 / 腰带 / 衣纹 / 发髻 / 地线各为一笔。
影子是唯一保留实心的部分——它是"墨"。

几何在 256x256 画布上定义。输出：logo-mark.svg / logo-mask.png / logo.png。
"""
from __future__ import annotations

import math
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.normpath(os.path.join(HERE, "..", "frontend", "assets"))

S = 256
SS = 4
R = S * SS


# ---------------------------------------------------------------- 曲线工具
def _cr(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return (
        0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
        0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
    )


def catmull(pts, seg=28, closed=False):
    if closed:
        p = [pts[-1]] + list(pts) + [pts[0], pts[1]]
    else:
        p = [pts[0]] + list(pts) + [pts[-1]]
    out = []
    for i in range(1, len(p) - 2):
        for k in range(seg):
            out.append(_cr(p[i - 1], p[i], p[i + 1], p[i + 2], k / seg))
    if not closed:
        out.append(pts[-1])
    return out


def lw(widths, frac):
    if len(widths) == 1:
        return widths[0]
    x = frac * (len(widths) - 1)
    i = min(int(x), len(widths) - 2)
    f = x - i
    f = f * f * (3 - 2 * f)
    return widths[i] * (1 - f) + widths[i + 1] * f


def resample(dense, step=0.35):
    out = [dense[0]]
    acc = 0.0
    for a, b in zip(dense, dense[1:]):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        acc += d
        while acc >= step and d:
            t = 1 - (acc - step) / d
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            acc -= step
    out.append(dense[-1])
    return out


def ell(cx, cy, rx, ry, rot=0.0, n=72):
    a = math.radians(rot)
    ca, sa = math.cos(a), math.sin(a)
    return [(cx + rx * math.cos(t) * ca - ry * math.sin(t) * sa,
             cy + rx * math.cos(t) * sa + ry * math.sin(t) * ca)
            for t in [k * 2 * math.pi / n for k in range(n)]]


def stroke(d, pts, widths, closed=False, fill=255):
    dense = resample(catmull(pts, closed=closed))
    n = len(dense) - 1
    for i, (x, y) in enumerate(dense):
        r = lw(widths, i / n) / 2 * SS
        if r <= 0.05:
            continue
        d.ellipse([x * SS - r, y * SS - r, x * SS + r, y * SS + r], fill=fill)


def shape(d, pts, fill=255):
    d.polygon([(x * SS, y * SS) for x, y in catmull(pts, closed=True)], fill=fill)


def disc(d, cx, cy, r, fill=255):
    d.ellipse([(cx - r) * SS, (cy - r) * SS, (cx + r) * SS, (cy + r) * SS], fill=fill)


# ---------------------------------------------------------------- 构图（256 画布）
# 人站在右侧偏中、背对镜头；影子从脚下向左后方拉长。
HEAD = (170, 50, 11, 13.5)                                   # 头（小实心）
HAIR = [(158, 42), (166, 34), (176, 32), (184, 40), (183, 50)]   # 发髻：一笔从左挑起到右
HAIR_W = [0, 2.5, 3.2, 3, 0]
NECK = [(170, 63), (170, 72)]
# 袍身：左右两条轮廓线，下摆向左飘起
ROBE_L = [(159, 80), (150, 92), (146, 112), (142, 138), (137, 166), (130, 196), (120, 218), (112, 226)]
ROBE_L_W = [6, 7.5, 7, 6.5, 6, 5, 4, 0]
ROBE_R = [(183, 78), (192, 92), (196, 112), (198, 138), (200, 166), (204, 196), (210, 216), (214, 222)]
ROBE_R_W = [6, 7.5, 7, 6.5, 6, 5, 4, 0]
HEM = [(112, 226), (130, 226), (150, 224), (172, 223), (194, 222), (214, 222)]   # 下摆
HEM_W = [0, 2.5, 3.5, 3.5, 2.5, 0]
SHOULDER = [(157, 82), (166, 76), (178, 76), (186, 80)]      # 肩线一笔
SHOULDER_W = [3, 4, 4, 3]
COLLAR = [(164, 76), (170, 84), (177, 76)]                   # 领口（V）
COLLAR_W = [0, 2.2, 0]
ARM_UP = [(160, 90), (149, 112), (138, 134), (126, 152), (116, 164)]     # 抬起的手臂（袖子）
ARM_UP_W = [7, 6.5, 5.5, 4.5, 3]
SLEEVE_UP = [(155, 100), (147, 116), (140, 132)]            # 袖口一笔
SLEEVE_UP_W = [0, 1.8, 0]
HAND_UP = (112, 168)
ARM_DOWN = [(190, 90), (199, 114), (206, 138), (211, 158)]             # 下垂的手臂
ARM_DOWN_W = [7, 6.5, 5.5, 3.5]
HAND_DOWN = (212, 166)
FOLD_1 = [(161, 104), (155, 136), (149, 168), (144, 198)]    # 衣纹：带弧度、长短错开
FOLD_1_W = [0, 1.5, 1.8, 0]
FOLD_2 = [(183, 98), (186, 126), (186, 152), (184, 170)]
FOLD_2_W = [0, 1.5, 1.5, 0]
FOLD_3 = [(172, 108), (170, 138), (169, 162)]
FOLD_3_W = [0, 1.4, 0]
SASH = [(150, 140), (166, 136), (184, 140)]                  # 腰带
SASH_W = [0, 2, 0]
# 影子：实心，向左后方拉长；影子的手伸向人的手
SHADOW = [
    (152, 216), (136, 226), (118, 232), (100, 234), (86, 231), (76, 226), (70, 220),
    (62, 216), (54, 214), (50, 208),
    (42, 204), (36, 198), (32, 190), (32, 180), (36, 170), (44, 162),
    (52, 156), (60, 154), (68, 158),
    (74, 166), (76, 176),
    (86, 186), (100, 194), (116, 204), (132, 210), (144, 214),
]
GROUND = [(118, 224), (150, 223), (186, 222), (222, 223)]
GROUND_W = [0, 2.5, 3, 0]


ROBE_FILL = [(159, 80), (150, 92), (146, 112), (142, 138), (137, 166), (130, 196), (120, 218),
            (130, 224), (150, 223), (172, 222), (194, 222), (214, 222),
            (210, 216), (204, 196), (200, 166), (198, 138), (196, 112), (192, 92), (183, 78)]


def render_mask(size, robe_fill=0):
    """robe_fill: 袍身内部填充灰度（0–255）；小尺寸用 >0 保证人形不散。"""
    im = Image.new("L", (R, R), 0)
    d = ImageDraw.Draw(im)
    shape(d, SHADOW)
    stroke(d, GROUND, GROUND_W)
    # 袍身
    if robe_fill:
        shape(d, ROBE_FILL, fill=robe_fill)
    stroke(d, ROBE_L, ROBE_L_W)
    stroke(d, ROBE_R, ROBE_R_W)
    stroke(d, HEM, HEM_W)
    stroke(d, SHOULDER, SHOULDER_W)
    stroke(d, COLLAR, COLLAR_W)
    stroke(d, FOLD_1, FOLD_1_W)
    stroke(d, FOLD_2, FOLD_2_W)
    stroke(d, FOLD_3, FOLD_3_W)
    stroke(d, SASH, SASH_W)
    # 头 / 发 / 颈

    shape(d, ell(*HEAD))
    stroke(d, HAIR, HAIR_W)
    stroke(d, NECK, [4, 4])
    # 两臂两手
    stroke(d, ARM_UP, ARM_UP_W)
    stroke(d, SLEEVE_UP, SLEEVE_UP_W, fill=0)
    disc(d, HAND_UP[0], HAND_UP[1], 5)
    stroke(d, ARM_DOWN, ARM_DOWN_W)
    disc(d, HAND_DOWN[0], HAND_DOWN[1], 4.8)
    return im.resize((size, size), Image.LANCZOS)


def path_of(pts, closed=True):
    p = catmull(pts, closed=closed)
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in p) + (" Z" if closed else "")


def outline(pts, widths):
    dense = resample(catmull(pts), 0.5)
    n = len(dense) - 1
    left, right = [], []
    for i, (x, y) in enumerate(dense):
        a, b = dense[max(i - 1, 0)], dense[min(i + 1, n)]
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy) or 1
        nx, ny = -dy / L, dx / L
        r = lw(widths, i / n) / 2
        left.append((x + nx * r, y + ny * r))
        right.append((x - nx * r, y - ny * r))
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in left + right[::-1]) + " Z"


def write_svg(path):
    g = ['  <g fill="#000">']
    g.append(f'    <path d="{path_of(SHADOW)}"/>')
    g.append(f'    <path d="{outline(GROUND, GROUND_W)}"/>')
    for name, (pts, w) in {
        "ROBE_L": (ROBE_L, ROBE_L_W), "ROBE_R": (ROBE_R, ROBE_R_W), "HEM": (HEM, HEM_W),
        "SHOULDER": (SHOULDER, SHOULDER_W), "COLLAR": (COLLAR, COLLAR_W),
        "FOLD_1": (FOLD_1, FOLD_1_W), "FOLD_2": (FOLD_2, FOLD_2_W), "FOLD_3": (FOLD_3, FOLD_3_W), "SASH": (SASH, SASH_W),
        "HAIR": (HAIR, HAIR_W), "NECK": (NECK, [4, 4]),
        "ARM_UP": (ARM_UP, ARM_UP_W), "ARM_DOWN": (ARM_DOWN, ARM_DOWN_W),
    }.items():
        g.append(f'    <path d="{outline(pts, w)}"/>')
    g.append(f'    <path d="{path_of(ell(*HEAD))}"/>')
    g.append(f'    <circle cx="{HAND_UP[0]}" cy="{HAND_UP[1]}" r="5"/>')
    g.append(f'    <circle cx="{HAND_DOWN[0]}" cy="{HAND_DOWN[1]}" r="4.8"/>')
    g.append("  </g>")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256">\n'
        "  <!-- 回声 logo 源：背对镜头的人，一手下垂、一手向下探，与地面上向侧后方拉长的影子相牵。\n"
        "       人物为粗细变化的笔触线描（袍身两条轮廓线、下摆、肩线、领口、衣纹、腰带、发髻、两臂），影子为实心。 -->\n"
        + "\n".join(g) + "\n</svg>\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)


def write_pngs():
    # 顶栏 42px：袍身半填，保证小尺寸人形成立
    m = render_mask(256, robe_fill=110)
    rgba = Image.new("RGBA", (256, 256), (44, 94, 61, 0))
    rgba.putalpha(m)
    rgba.save(os.path.join(ASSETS, "logo-mask.png"), optimize=True)
    m128 = render_mask(128, robe_fill=110)
    fav = Image.new("RGBA", (128, 128), (44, 94, 61, 0))
    fav.putalpha(m128)
    fav.save(os.path.join(ASSETS, "logo.png"), optimize=True)


def preview():
    m = render_mask(512, robe_fill=110)
    bg = Image.new("RGBA", (512, 512), (244, 241, 232, 255))
    ink = Image.new("RGBA", (512, 512), (44, 94, 61, 255))
    Image.composite(ink, bg, m).save(os.path.join(ASSETS, "_preview-logo.png"))
    m42 = render_mask(42, robe_fill=110)
    small = Image.composite(Image.new("RGBA", (42, 42), (44, 94, 61, 255)),
                            Image.new("RGBA", (42, 42), (244, 241, 232, 255)), m42)
    small.resize((336, 336), Image.NEAREST).save(os.path.join(ASSETS, "_preview-logo-42.png"))


if __name__ == "__main__":
    os.makedirs(ASSETS, exist_ok=True)
    write_svg(os.path.join(ASSETS, "logo-mark.svg"))
    write_pngs()
    preview()
    print("ok")
