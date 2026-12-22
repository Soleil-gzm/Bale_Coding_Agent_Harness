"""原子写文件。

先写同目录下的临时文件，再 replace 到目标路径。
这样进程在写到一半时崩溃，目标文件要么是旧内容，要么是新内容，
不会留下半截 JSON，下次 resume 也就不会因为文件损坏而读不出来。
"""

import os
from pathlib import Path


def native_path(path):
    """把路径转成能绕过 Windows MAX_PATH（260 字符）限制的形式。

    Windows 上不加前缀时，路径一旦超过 260 字符，open() 会抛
    FileNotFoundError（而不是报"路径过长"），定位成本很高。
    调用方传到 run 目录的路径（工作区 + .bale/runs/<id>/blobs/<hash>.txt）
    在深层临时目录里很容易越过这个长度。\\\\?\\ 前缀可以按原样传给系统调用，
    在 POSIX 上则直接返回原字符串。
    """
    if os.name != "nt":
        return str(path)
    absolute = os.path.abspath(str(path))
    if absolute.startswith("\\\\?\\"):
        return absolute
    if absolute.startswith("\\\\"):  # UNC 共享路径
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def write_text_atomic(path, text):
    path = Path(path)
    # 目录和临时文件都走长路径形式，避免深层 run 目录写失败。
    Path(native_path(path.parent)).mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    native_temp = native_path(temp_path)
    with open(native_temp, "w", encoding="utf-8") as handle:
        handle.write(text)
    try:
        os.replace(native_temp, native_path(path))
    except OSError:
        try:
            os.unlink(native_temp)
        except OSError:
            pass
        raise
    return path
