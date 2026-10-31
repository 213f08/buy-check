"""清除 04/05 两张截图里残留的 DeepSeek 光标标记（一次性修复脚本）。

04：标记压在「搜索整理」按钮右下角——按钮区域填按钮色，背景区域逐行取右邻像素填充；
05：左上角残块——逐行取右邻像素填充。
"""
from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).resolve().parents[1] / "publish-assets"


def fill_row_from_right(im, x0, y0, x1, y1, sample_x):
    px = im.load()
    for y in range(y0, y1):
        color = px[sample_x, y]
        for x in range(x0, x1):
            px[x, y] = color


def fill_rect(im, x0, y0, x1, y1, sample):
    px = im.load()
    color = px[sample]
    for y in range(y0, y1):
        for x in range(x0, x1):
            px[x, y] = color


# ---- 04 自由检索：标记 (约 353,253)-(550,287)，左半压在按钮上 ----
p4 = ASSETS / "04-自由检索.png"
im4 = Image.open(p4).convert("RGB")
# 按钮底边被标记遮住的一小块：填按钮深色（采样按钮内部空白处）
fill_rect(im4, 340, 246, 400, 265, (300, 222))
# 标记的背景部分：逐行从右侧取色填充
fill_row_from_right(im4, 400, 242, 566, 286, 572)
im4.save(p4)
print("04 fixed")

# ---- 05 实时行情线索：左上角残块 ----
p5 = ASSETS / "05-实时行情线索.png"
im5 = Image.open(p5).convert("RGB")
fill_row_from_right(im5, 0, 0, 38, 34, 44)
im5.save(p5)
print("05 fixed")
