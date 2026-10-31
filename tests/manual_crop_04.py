"""04 终版：用重截的结果列表图，左裁 130px 去掉左上角光标标记（保留约 90% 宽）。"""
from pathlib import Path

from PIL import Image

src = Path(__file__).resolve().parents[1] / "shots" / "free-retake2.png"
dst = Path(__file__).resolve().parents[1] / "publish-assets" / "04-自由检索.png"

im = Image.open(src).convert("RGB")
w, h = im.size
cropped = im.crop((130, 0, w, h))
cropped.save(dst)
print(f"{w}x{h} -> {cropped.width}x{cropped.height}")
