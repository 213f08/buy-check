"""04 二次修复：分层清除按钮右侧的标记残块。"""
from pathlib import Path

from PIL import Image

p = Path(__file__).resolve().parents[1] / "publish-assets" / "04-自由检索.png"
im = Image.open(p).convert("RGB")
px = im.load()


def fill_row_from_right(x0, y0, x1, y1, sample_x):
    for y in range(y0, y1):
        color = px[sample_x, y]
        for x in range(x0, x1):
            px[x, y] = color


def fill_rect(x0, y0, x1, y1, sample):
    color = px[sample]
    for y in range(y0, y1):
        for x in range(x0, x1):
            px[x, y] = color


# 1) 背景主区：逐行从右侧取色（右侧同一高度是干净米色）
fill_row_from_right(393, 236, 572, 286, 578)
# 2) 按钮上被标记遮住的角：填按钮深色（采样按钮内部无文字处）
fill_rect(348, 240, 393, 262, (285, 230))
# 3) 按钮下方、左边缘的残留：此时 x=398 已是净背景色
fill_row_from_right(338, 264, 393, 289, 398)

im.save(p)
print("04 re-fixed")
