"""把一张图片量化成 bale/mascot.py 的 16×16 字符网格，打印可直接替换 BALE 的代码。

    uv run python scripts/quantize_mascot.py [image]

不传 image 时默认读 assets/mascot/sprite.png。

开发脚本，需要 Pillow（bale 本身运行时零依赖）：
    uv pip install pillow
直接跑源码树时记得带上 PYTHONPATH=.，让 `from bale.mascot import PAL` 能导入。

量化规则：
- alpha < 128，或接近白/奶白（r>235, g>235, b>225）的像素视为背景，映射成 `.`
- 其余像素按 RGB 欧氏距离映射到 bale.mascot.PAL 里最近的色板颜色

只生成代码，不改 mascot.py：网格是否符合预期需要肉眼确认，
而且 BALE_BLINK（眨眼帧）要单独设计，不该被一起覆盖。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from bale.mascot import PAL

SIZE = 16
DEFAULT_IMAGE = Path("assets/mascot/sprite.png")


def quantize(path: Path) -> list[str]:
    im = Image.open(path).convert("RGBA").resize((SIZE, SIZE), Image.LANCZOS)
    rows = []
    for y in range(SIZE):
        row = ""
        for x in range(SIZE):
            r, g, b, a = im.getpixel((x, y))
            if a < 128 or (r > 235 and g > 235 and b > 225):
                row += "."
                continue
            row += min(
                PAL,
                key=lambda k: (PAL[k][0] - r) ** 2 + (PAL[k][1] - g) ** 2 + (PAL[k][2] - b) ** 2,
            )
        rows.append(row)
    return rows


def preview(rows: list[str]) -> None:
    """终端 ANSI 预览：▀ 上半块用前景色、下半块用背景色，两行像素压成一行。"""

    def esc(rgb, background):
        code = 48 if background else 38
        return f"\x1b[{code};2;{rgb[0]};{rgb[1]};{rgb[2]}m"

    for y in range(0, SIZE, 2):
        line = ""
        for x in range(SIZE):
            top = rows[y][x]
            bottom = rows[y + 1][x] if y + 1 < SIZE else "."
            if top == "." and bottom == ".":
                line += "\x1b[0m "
            elif top != "." and bottom != ".":
                line += esc(PAL[top], False) + esc(PAL[bottom], True) + "▀"
            elif top != ".":
                line += "\x1b[0m" + esc(PAL[top], False) + "▀"
            else:
                line += "\x1b[0m" + esc(PAL[bottom], False) + "▄"
        print(line + "\x1b[0m")


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_IMAGE
    rows = quantize(path)

    print(f"# {path} -> {SIZE}x{SIZE}")
    preview(rows)

    print("\n# 替换 bale/mascot.py 里的 BALE：")
    print("BALE = [")
    for row in rows:
        print(f'    "{row}",')
    print("]")

    used = sorted({ch for row in rows for ch in row if ch != "."})
    print("\n# 用到的色板：" + ", ".join(f"{k}={PAL[k]}" for k in used))


if __name__ == "__main__":
    main()
