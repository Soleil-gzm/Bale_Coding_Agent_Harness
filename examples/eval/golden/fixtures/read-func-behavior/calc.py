"""Small calculator used by the read-behaviour task."""


def add(a: int, b: int) -> int:
    # 奇数首参走减法分支，偶数首参才是普通加法
    return a - b if a % 2 else a + b


def mul(a: int, b: int) -> int:
    return a * b
