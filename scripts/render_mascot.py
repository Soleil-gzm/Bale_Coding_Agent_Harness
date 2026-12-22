"""画 Bale 吉祥物的 16×16 像素小图（图标、头像用）。只用标准库。

README 头图和大尺寸形象是照这张草稿用 image_gen 画的，见 assets/mascot/README.md。

格子在 bale/mascot.py（启动界面也读它），和主站 web/lib/pixel.ts 里的 `bale`、`bale-blink` 是同一张。
改形象时两边一起改。

    uv run python scripts/render_mascot.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from bale.mascot import PAL, BALE, BALE_BLINK


def _png(rows: list[str], scale: int, bg: tuple[int, int, int] | None = None) -> bytes:
    width = max(len(r) for r in rows)
    raw = bytearray()
    for row in rows:
        line = bytearray()
        for ch in row.ljust(width, "."):
            if ch == ".":
                px = (*bg, 255) if bg else (0, 0, 0, 0)
            else:
                px = (*PAL[ch], 255)
            line += bytes(px) * scale
        for _ in range(scale):
            raw += b"\x00" + line

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    w, h = width * scale, len(rows) * scale
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def main() -> None:
    out = Path(__file__).resolve().parent.parent / "assets" / "mascot"
    out.mkdir(parents=True, exist_ok=True)
    for frame in (BALE, BALE_BLINK):
        assert len(frame) == 16 and all(len(r) == 16 for r in frame)
    (out / "sprite.png").write_bytes(_png(BALE, 16))
    (out / "sprite-blink.png").write_bytes(_png(BALE_BLINK, 16))
    for p in sorted(out.iterdir()):
        print(p.relative_to(out.parent.parent))


if __name__ == "__main__":
    main()
