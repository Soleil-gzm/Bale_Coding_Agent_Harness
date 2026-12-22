"""Git 查询保护与控制文件变更检测。"""

import hashlib
import os
from pathlib import Path
import stat
import subprocess

# status 会调用 core.fsmonitor 指定的程序。
# status 检查文件内容时会调用属性指定的 filter 驱动，驱动名需从配置中读取。
# status 刷新并写入索引时会触发 post-index-change，因此禁用 core.hooksPath。
# log.showSignature 会让 log 调用 gpg.program 验证签名。
# bale 的查询不执行 fetch 或 diff，因此不列 core.sshCommand、credential.helper 和 diff textconv/external。
_GIT_OPTIONS = ("core.fsmonitor=false", "core.hooksPath=/dev/null", "log.showSignature=false")


def safe_git_prefix(cwd):
    """返回 ["git", "--no-pager", "-c", ...]；要多次调用时取一次复用，省掉每次读配置的子进程。"""
    argv = ["git", "--no-pager"]
    for option in _GIT_OPTIONS:
        argv.extend(["-c", option])
    try:
        result = subprocess.run(
            ["git", "--no-pager", "config", "--null", "--name-only", "--get-regexp", r"^filter\."],
            cwd=cwd, capture_output=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return argv

    drivers = set()
    for key in os.fsdecode(result.stdout).split("\0"):
        driver, separator, _ = key.removeprefix("filter.").rpartition(".")
        if separator and driver:
            drivers.add(driver)
    for driver in sorted(drivers):
        for setting in ("clean=", "smudge=", "process=", "required=false"):
            argv.extend(["-c", f"filter.{driver}.{setting}"])
    return argv


def safe_git_argv(args, cwd):
    return [*safe_git_prefix(cwd), *args]


def run_git(args, cwd, timeout=5, prefix=None):
    argv = [*(prefix or safe_git_prefix(cwd)), *args]
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=True, timeout=timeout)


def _control_paths(common, gitdir):
    yield common / "config"
    yield gitdir / "config.worktree"
    for tree in (common / "hooks", common / "info"):
        if tree.is_symlink():
            yield tree
            continue
        for directory, dirs, files in os.walk(tree):
            dirs.sort()
            for name in dirs:
                path = Path(directory) / name
                if path.is_symlink():
                    yield path
            for name in sorted(files):
                yield Path(directory) / name


def git_control_snapshot(root):
    # config 可指定 fsmonitor、hooksPath、过滤器和别名，hooks 和 info/attributes 也能执行或配置程序。
    # 这里只记录变化供提示，不阻止或撤销写入。
    root = Path(root).resolve()
    gitdir = root / ".git"
    try:
        if not gitdir.is_dir():
            if not gitdir.is_file():
                return {}
            prefix, sep, target = os.fsdecode(gitdir.read_bytes()).strip().partition(":")
            if prefix != "gitdir" or not sep or not target.strip():
                return {}
            gitdir = root / target.strip()
        gitdir = gitdir.resolve()
        common_file = gitdir / "commondir"
        common = gitdir
        if common_file.is_file():
            common = (gitdir / os.fsdecode(common_file.read_bytes()).strip()).resolve()
    except (OSError, RuntimeError, ValueError):
        return {}

    snapshot = {}
    for path in _control_paths(common, gitdir):
        try:
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                digest = "symlink:" + os.readlink(path)
            elif stat.S_ISREG(mode):
                hasher = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(65536), b""):
                        hasher.update(chunk)
                digest = hasher.hexdigest()
            else:
                continue
        except OSError:
            continue
        display = path.relative_to(root) if path.is_relative_to(root) else path
        snapshot[display.as_posix()] = f"{digest}:{mode & 0o111:o}"
        if len(snapshot) >= 2000:
            break
    return snapshot


def diff_git_control(before, after):
    changes = [f"created:{path}" for path in after.keys() - before.keys()]
    changes.extend(f"deleted:{path}" for path in before.keys() - after.keys())
    changes.extend(f"modified:{path}" for path in before.keys() & after.keys() if before[path] != after[path])
    return sorted(changes)
