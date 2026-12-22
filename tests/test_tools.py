import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from bale.tool_context import ToolContext
from bale.tools import build_tool_registry, tool_delegate, tool_read_file, tool_run_shell, tool_search


@pytest.fixture
def search_context(tmp_path):
    return ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: (tmp_path / raw_path).resolve(),
        shell_env_provider=dict,
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_search_treats_dash_pattern_as_text(tmp_path, search_context):
    # 没加 -e 时，rg 会把 --pre=sh 当选项，对每个文件执行 sh <file>，payload.txt 就会建出 pwned.txt。
    marker = tmp_path / "pwned.txt"
    (tmp_path / "payload.txt").write_text(f"touch {marker}\n", encoding="utf-8")
    (tmp_path / "flags.txt").write_text("# use --pre=sh here\n", encoding="utf-8")

    result = tool_search(search_context, {"pattern": "--pre=sh", "path": "."})

    assert not marker.exists()
    assert "flags.txt:1:# use --pre=sh here" in result


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_search_treats_files_option_as_text(tmp_path, search_context):
    (tmp_path / "flags.txt").write_text("use --files here\n", encoding="utf-8")
    (tmp_path / "unrelated.txt").touch()

    result = tool_search(search_context, {"pattern": "--files", "path": "."})

    assert "flags.txt:1:use --files here" in result
    assert "unrelated.txt" not in result


@pytest.mark.skipif(sys.platform == "win32", reason="shebang-based rg shim is a POSIX-only mechanism")
def test_search_passes_dash_pattern_as_rg_argument(tmp_path, search_context, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    rg = bin_dir / "rg"
    rg.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "Path('argv.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    rg.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)

    tool_search(search_context, {"pattern": "--pre=sh", "path": "."})

    argv = json.loads((tmp_path / "argv.json").read_text(encoding="utf-8"))
    pattern_index = argv.index("-e") + 1
    assert argv[pattern_index] == "--pre=sh"
    assert argv[pattern_index + 1:] == ["--", str(tmp_path.resolve())]


def test_search_fallback_treats_dash_pattern_as_text(tmp_path, search_context, monkeypatch):
    monkeypatch.setattr("bale.tools.shutil.which", lambda name: None)
    (tmp_path / "flags.txt").write_text("x -n y\n", encoding="utf-8")

    result = tool_search(search_context, {"pattern": "-n", "path": "."})

    assert "flags.txt:1:x -n y" in result


def test_tool_context_supports_file_tools_without_full_bale(tmp_path):
    (tmp_path / "sample.txt").write_text("alpha\n", encoding="utf-8")
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: (tmp_path / raw_path).resolve(),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    result = tool_read_file(context, {"path": "sample.txt", "start": 1, "end": 1})

    assert "# sample.txt" in result
    assert "alpha" in result


@pytest.mark.parametrize(("command", "expected"), [
    (r"printf 'a\nb\n'; printf 'c\nd\n' >&2", "exit_code: 0\nstdout:\na\nb\nstderr:\nc\nd"),
    (r"printf 'hi\n'", "exit_code: 0\nstdout:\nhi\nstderr:\n(empty)"),
])
def test_run_shell_output(tmp_path, command, expected):
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: (tmp_path / raw_path).resolve(),
        shell_env_provider=lambda: {"PATH": os.environ["PATH"]},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    assert tool_run_shell(context, {"command": command}) == expected


def test_delegate_uses_context_spawn_without_runtime_import(tmp_path):
    calls = []
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: calls.append(args) or "delegate_result:\nDone",
    )

    result = tool_delegate(context, {"task": "inspect README.md", "max_steps": 2})

    assert result == "delegate_result:\nDone"
    assert calls == [{"task": "inspect README.md", "max_steps": 2}]


def test_build_tool_registry_binds_runners_to_tool_context(tmp_path):
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=1,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    tools = build_tool_registry(context)

    assert "read_file" in tools
    assert "delegate" not in tools
