"""04 三修：清除按钮右下方的阴影残留带。"""
from pathlib import Path

from PIL import Image

p = Path(__file__).resolve().parents[1] / "publish-assets" / "04-自由检索.png"
im = Image.open(p).convert("RGB")
px = im.load()

for y in range(263, 299):
    color = px[446, y]
    for x in range(336, 442):
        px[x, y] = color

im.save(p)
print("done")
