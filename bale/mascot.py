"""Bale 吉祥物的 16×16 像素格子：启动界面、scripts/render_mascot.py 出的 PNG 都读这一份。

格子和主站 web/lib/pixel.ts 里的 `bale`、`bale-blink` 是同一张：一个字母一种颜色，`.` 是透明。
改形象时两边一起改。
"""

PAL = {
    "K": (0x3A, 0x2B, 0x30),  # 描边：芭乐籽深棕
    "T": (0x4F, 0x8F, 0x5C),  # 青皮绿：机身
    "t": (0xFF, 0xD2, 0xCC),  # 果肉浅粉：眼睛、光标、天线灯
    "D": (0x8C, 0x3A, 0x55),  # 屏幕：红心果肉
    "P": (0xFF, 0x7D, 0x8C),  # 熟果粉：腮红
    "W": (0xFF, 0xFF, 0xFF),
}

# 一台会走路的小终端：天线头上一颗灯，屏幕就是脸，嘴是光标 `_`
# 造型不变，配色从青皮绿机身换成新形象的果肉粉（assets/mascot/sprite.png 的主色）。
BALE = [
    ".......KK.......",
    "......KPPK......",
    "......KPPK......",
    ".......KK.......",
    "..KKKKKKKKKKKK..",
    ".KttttttttttttK.",
    ".KtKKKKKKKKKKtK.",
    ".KtKDDDDDDDDKtK.",
    ".KtKDWDDDDWDKtK.",
    ".KtKDWDDDDWDKtK.",
    ".KtKPDDDDDDPKtK.",
    ".KtKDDDPPDDDKtK.",
    ".KtKKKKKKKKKKtK.",
    ".KttttttttttttK.",
    "..KKKKKKKKKKKK..",
    "...KK......KK...",
]

# 眨眼：眼睛只剩一条线，天线灯和光标灭掉（和 BALE 交替就是在“想”）
BALE_BLINK = [
    ".......KK.......",
    "......KDDK......",
    "......KDDK......",
    ".......KK.......",
    "..KKKKKKKKKKKK..",
    ".KttttttttttttK.",
    ".KtKKKKKKKKKKtK.",
    ".KtKDDDDDDDDKtK.",
    ".KtKDDDDDDDDKtK.",
    ".KtKDWWDDWWDKtK.",
    ".KtKPDDDDDDPKtK.",
    ".KtKDDDDDDDDKtK.",
    ".KtKKKKKKKKKKtK.",
    ".KttttttttttttK.",
    "..KKKKKKKKKKKK..",
    "...KK......KK...",
]
