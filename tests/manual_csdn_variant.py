"""生成 CSDN 草稿专用版：把失效的本地图片行替换为简短贴图标记。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
src = (ROOT / "blog-draft.md").read_text(encoding="utf-8")

counter = {"n": 0}


def replace_image_line(match: re.Match) -> str:
    counter["n"] += 1
    filename = match.group(2).split("/")[-1]
    return f"【贴图 {counter['n']} / 5：拖入 {filename}】"


# 只替换图片行：![alt](publish-assets/xxx.png)
out = re.sub(
    r"^!\[([^]]*)\]\((publish-assets/[^)]+)\)$",
    replace_image_line,
    src,
    flags=re.M,
)

(ROOT / "blog-csdn.md").write_text(out, encoding="utf-8")
images_left = len(re.findall(r"^!\[", out, flags=re.M))
print(f"标记 {counter['n']} 个，剩余图片行 {images_left} 个 -> blog-csdn.md")
