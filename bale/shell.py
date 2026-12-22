"""Cross-platform shell abstraction for run_shell.

Why this exists: Bale targets coding agents that run real shell commands.
On Unix the natural interpreter is bash/sh; on Windows ``subprocess.run(..., shell=True)``
picks cmd.exe, which does not understand ``printf``, ``env -C``, ``function f {}``,
``cp`` or ``./script.sh``. Rather than teaching the model to write cmd.exe syntax
(which would make the agent platform-specific), this module picks a shell per
platform and exposes a single ``run_shell_command`` entry point.

Design rules (taken from cross-platform shell lessons):
1. Decide which shell parses the command before executing it; never mix bash and
   cmd operators/builtins in one command string.
2. Pass the working directory via ``cwd=`` instead of ``cd ... && ...`` chaining.
3. Quote paths/values using the chosen shell's quoting rules.

Shell selection order (first usable wins):
- ``BALE_SHELL`` env var: explicit override, e.g. ``BALE_SHELL=bash`` or a full path.
- Windows: look for a *real* POSIX shell (Git for Windows, MSYS2, Cygwin). We
  explicitly skip ``C:\\WINDOWS\\system32\\bash.exe`` because that is the WSL
  launcher, not a usable POSIX shell for ad-hoc commands.
- Other platforms: ``/bin/sh`` (always present on POSIX systems).
- Fallback: the platform default (``cmd.exe`` on Windows, ``/bin/sh`` elsewhere).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class ShellSpec:
    """How to invoke a shell and how it interprets arguments."""

    argv: list[str]
    kind: str  # "posix" | "windows_cmd"
    source: str  # how the spec was resolved (for diagnostics)


# The WSL launcher ships inside C:\Windows\System32 and is picked up by `where bash`,
# but it cannot run ad-hoc POSIX commands the way Git's bash can (it wants a
# distribution installed and outputs UTF-16). Treat it as unusable.
_WSL_LAUNCHER_PATHS = {
    os.path.normcase(r"C:\Windows\System32\bash.exe"),
    os.path.normcase(r"C:\Windows\System32\sh.exe"),
}


def _is_wsl_launcher(path: str) -> bool:
    return os.path.normcase(path) in _WSL_LAUNCHER_PATHS


def _looks_like_posix_shell(path: str) -> bool:
    base = os.path.basename(path).lower()
    return base.startswith(("sh", "bash", "zsh", "ksh", "dash"))


def detect_shell() -> ShellSpec:
    """Return the shell spec Bale should use for ``run_shell``.

    Resolution is deterministic and cached per process. Tests can monkeypatch
    ``bale.shell.detect_shell`` to force a specific spec.
    """
    override = os.environ.get("BALE_SHELL", "").strip()
    if override:
        resolved = shutil.which(override) or override
        return ShellSpec(argv=[resolved, "-c"], kind="posix", source=f"BALE_SHELL={override}")

    if sys.platform == "win32":
        # Prefer a real POSIX shell (Git for Windows / MSYS2 / Cygwin). Skip the
        # WSL launcher in System32.
        for candidate in ("bash", "sh", "git-bash"):
            found = shutil.which(candidate)
            if found and _looks_like_posix_shell(found) and not _is_wsl_launcher(found):
                return ShellSpec(argv=[found, "-c"], kind="posix", source=f"which:{candidate}")
        # Fallback: cmd.exe. The model's bash-style commands may fail here, but at
        # least bale degrades gracefully instead of crashing.
        comspec = os.environ.get("COMSPEC") or os.path.join(
            os.environ.get("SystemRoot", "C:\\Windows"), "System32", "cmd.exe"
        )
        return ShellSpec(argv=[comspec, "/c"], kind="windows_cmd", source="comspec:fallback")

    return ShellSpec(argv=["/bin/sh", "-c"], kind="posix", source="default:/bin/sh")


def run_shell_command(command: str, cwd: str, env: dict, timeout: int) -> subprocess.CompletedProcess:
    """Execute ``command`` with the detected shell.

    Returns the raw CompletedProcess so callers can read returncode/stdout/stderr.
    Raises subprocess.TimeoutExpired on timeout (caller formats the error).
    """
    spec = detect_shell()
    return subprocess.run(
        spec.argv + [command],
        cwd=cwd,
        shell=False,  # never let cmd re-parse; we already chose the interpreter.
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def is_posix() -> bool:
    """True when the selected shell understands POSIX syntax (bash/sh)."""
    return detect_shell().kind == "posix"


def normalize_verifier_command(command: str) -> str:
    """Make a verifier command runnable on Windows.

    Benchmark verifiers are written as ``python3 -m unittest ...`` or
    ``python3 -c "..."``. On Unix ``python3`` is usually on PATH; on Windows the
    interpreter that is running this test suite is almost never aliased as
    ``python3`` (returncode 9009 = command not found). Rewrite every ``python3``
    token to ``sys.executable`` so verifiers use the same interpreter that runs
    bale's own tests. We only replace bare ``python3`` tokens (not substrings
    like ``python3io``) to avoid mangling paths.
    """
    text = str(command).strip()
    executable = f'"{sys.executable}"'
    # Replace "python3" as a standalone word, including after && / || / ;.
    # Use a lambda replacement so backslashes in sys.executable are not treated
    # as regex escape sequences (e.g. "E:\Anaconda..." would raise re.error).
    text = re.sub(r"(?<![\w./-])python3(?![\w./-])", lambda _match: executable, text)
    return text
