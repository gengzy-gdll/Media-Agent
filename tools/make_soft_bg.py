#!/usr/bin/env python3
"""跳转页背景后处理：Seedream 竖版原图 → 1600x1250 的 `-soft` 页面背景。

流程：
  1. 裁掉底部水印（9%）；
  2. 取画眼所在的下半部分（y0 比例起），以高度撑满 1250 缩放；
  3. 贴右（可选左侧羽化到纸色，消除画纸与 CSS 底色的竖缝）或居中裁宽；
  4. 降饱和 / 降对比，再向 CSS 纸色混合；
  5. 顶部渐变让标题区安静；
  6. 纸白归一：把图里最亮 2% 像素映射到 CSS 纸色，消除画纸与页面底色的色差。

用法：
  python3 tools/make_soft_bg.py <src.jpg> <dst.jpg> --paper 238,246,244 --y0 0.36 [--left] [--blend 0.26] [--top 0.58]
"""
from __future__ import annotations

import argparse
import os

import numpy as np
from PIL import Image, ImageEnhance

W, H = 1600, 1250


def smooth(e0, e1, x):
    t = np.clip((x - e0) / max(e1 - e0, 1e-6), 0, 1)
    return t * t * (3 - 2 * t)


def white_balance(im: Image.Image, paper):
    a = np.asarray(im).astype(np.float32)
    lum = a.mean(axis=2).ravel()
    thr = np.percentile(lum, 98)
    paper_px = a.reshape(-1, 3)[lum >= thr].mean(axis=0)
    gain = np.array(paper, dtype=np.float32) / paper_px
    return Image.fromarray((a * gain).clip(0, 255).astype(np.uint8))


def run(src, dst, paper, y0, align, blend, top, mode="corner", blur=0.0):
    im = Image.open(src).convert("RGB")
    w, h = im.size
    if mode == "full":
        # 整图铺满画布：按宽度缩放，高度居中裁；不把画眼压到一角
        s = W / w
        im = im.resize((W, round(h * s)), Image.LANCZOS)
        if im.size[1] < H:
            c = Image.new("RGB", (W, H), paper); c.paste(im, (0, (H - im.size[1]) // 2)); im = c
        else:
            oy = (im.size[1] - H) // 2; im = im.crop((0, oy, W, oy + H))
        crop = white_balance(im, paper)
        if blur > 0:
            from PIL import ImageFilter
            crop = crop.filter(ImageFilter.GaussianBlur(blur))
        crop = ImageEnhance.Color(crop).enhance(0.9)
        crop = ImageEnhance.Contrast(crop).enhance(0.85)
        crop = Image.blend(crop, Image.new("RGB", crop.size, paper), blend)
        arr = np.asarray(crop).astype(np.float32)
        yy = np.arange(H)[:, None, None]
        a = 1 - top * (1 - smooth(0, 420, yy))
        arr = arr * a + np.array(paper, dtype=np.float32) * (1 - a)
        os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
        Image.fromarray(arr.clip(0, 255).astype(np.uint8)).save(dst, quality=86, optimize=True)
        print(f"{dst}: {W}x{H}  mode=full  blur={blur}  blend={blend}")
        return
    im = im.crop((0, 0, w, int(h * 0.915)))                 # 裁水印（新接口无水印时为无害裁切）
    w, h = im.size
    crop = im.crop((0, int(h * y0), w, h))
    s = H / crop.size[1]
    crop = crop.resize((round(crop.size[0] * s), H), Image.LANCZOS)
    left_edge = None
    if crop.size[0] >= W:
        if align == "right":
            crop = crop.crop((crop.size[0] - W, 0, crop.size[0], H))
        else:
            ox = (crop.size[0] - W) // 2
            crop = crop.crop((ox, 0, ox + W, H))
    else:
        canvas = Image.new("RGB", (W, H), paper)
        if align == "right":
            canvas.paste(crop, (W - crop.size[0], 0))
            left_edge = W - crop.size[0]
        else:
            canvas.paste(crop, ((W - crop.size[0]) // 2, 0))
        crop = canvas
    crop = white_balance(crop, paper)
    crop = ImageEnhance.Color(crop).enhance(0.85)
    crop = ImageEnhance.Contrast(crop).enhance(0.9)
    crop = Image.blend(crop, Image.new("RGB", crop.size, paper), blend)
    arr = np.asarray(crop).astype(np.float32)
    yy = np.arange(H)[:, None, None]
    xx = np.arange(W)[None, :, None]
    a = np.ones((H, W, 1), dtype=np.float32)
    if left_edge is not None:                              # 左侧羽化到纸色
        a = smooth(left_edge - 40, left_edge + 420, xx) * a
    a = a * (1 - top * (1 - smooth(0, 560, yy)))           # 顶部渐变
    arr = arr * a + np.array(paper, dtype=np.float32) * (1 - a)
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    Image.fromarray(arr.clip(0, 255).astype(np.uint8)).save(dst, quality=86, optimize=True)
    print(f"{dst}: {W}x{H}  src_crop_w={crop.size[0]}  left_fade={'yes' if left_edge is not None else 'no'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--paper", default="241,246,250", help="CSS 纸色 R,G,B（须与 styles.css 一致）")
    ap.add_argument("--y0", type=float, default=0.36, help="取景起始高度比例（画眼在下半部）")
    ap.add_argument("--align", choices=["right", "center"], default="center")
    ap.add_argument("--blend", type=float, default=0.26, help="向纸色混合比例")
    ap.add_argument("--top", type=float, default=0.58, help="顶部渐变强度")
    ap.add_argument("--mode", choices=["corner", "full"], default="corner",
                    help="corner=画眼贴一角；full=整图铺满 + 轻虚化（跳转页不与内容争抢）")
    ap.add_argument("--blur", type=float, default=2.2, help="mode=full 时的高斯虚化半径")
    a = ap.parse_args()
    paper = tuple(int(v) for v in a.paper.split(","))
    run(a.src, a.dst, paper, a.y0, a.align, a.blend, a.top, mode=a.mode, blur=a.blur)


if __name__ == "__main__":
    main()
