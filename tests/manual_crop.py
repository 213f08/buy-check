"""把 publish-assets 里的 5 张截图四边各裁 5%（保留 90% 宽高），原地覆盖。"""
from pathlib import Path

from PIL import Image

ASSETS = Path(__file__).resolve().parents[1] / "publish-assets"
RATIO = 0.05  # 每边裁 5%

for path in sorted(ASSETS.glob("*.png")):
    im = Image.open(path).convert("RGB")
    w, h = im.size
    dx, dy = round(w * RATIO), round(h * RATIO)
    cropped = im.crop((dx, dy, w - dx, h - dy))
    cropped.save(path)
    print(f"{path.name}: {w}x{h} -> {cropped.width}x{cropped.height}")
