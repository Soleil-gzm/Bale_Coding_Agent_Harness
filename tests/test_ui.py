"""终端呈现层：颜色开关、事件回调、运行时间线。"""

import io

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.cli import HELP_DETAILS, build_help, build_welcome
from bale.ui import (
    RunRenderer,
    Style,
    color_enabled,
    format_duration,
    pixel_art,
    tool_target,
)


class TtyBuffer(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return True


def build_agent(tmp_path, outputs, **kwargs):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    return Bale(
        model_client=FakeModelClient(outputs),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".bale" / "sessions"),
        approval_policy=kwargs.pop("approval_policy", "auto"),
        **kwargs,
    )


def test_color_is_off_for_pipes_and_no_color(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert color_enabled(TtyBuffer()) is True
    assert color_enabled(io.StringIO()) is False
    monkeypatch.setenv("NO_COLOR", "1")
    assert color_enabled(TtyBuffer()) is False


def test_disabled_style_returns_text_unchanged():
    style = Style(io.StringIO(), enabled=False)
    assert style.accent("bale") == "bale"
    assert style.prompt("bale> ") == "bale> "
    assert build_help(style) == HELP_DETAILS


def test_tool_target_and_duration_formatting():
    assert tool_target("read_file", {"path": "bale/cli.py", "start": 1}) == "bale/cli.py"
    assert tool_target("run_shell", {"command": "pytest\n  -q"}) == "pytest -q"
    assert tool_target("search", {"pattern": "TODO", "path": "src"}) == "TODO src"
    assert tool_target("mcp_tool", {"query": "x", "n": 2}) == "x"
    assert format_duration(0.25) == "250ms"
    assert format_duration(3.21) == "3.2s"
    assert format_duration(75) == "1m15s"


def test_colored_welcome_keeps_box_shape_and_draws_pixel_mascot(tmp_path):
    agent = build_agent(tmp_path, [])
    plain = build_welcome(agent, model="m", host="h")
    colored = build_welcome(agent, model="m", host="h", style=Style(TtyBuffer(), enabled=True))
    assert "\x1b[" in colored
    stripped = __import__("re").sub(r"\x1b\[[0-9;]*m", "", colored)
    # 颜色码不占位置：上色版和纯文本版每一行一样宽，盒子不歪
    assert [len(line) for line in stripped.splitlines()] == [len(line) for line in plain.splitlines()]
    # 能上色的终端画像素版吉祥物，纯文本退回 ASCII 版
    assert "▀" in stripped and "(o)" not in stripped
    assert "(o)" in plain and "▀" not in plain
    for text in ("bale", "local coding agent", "WORKSPACE", "MODEL", "APPROVAL", "SESSION"):
        assert text in stripped and text in plain


def test_pixel_art_packs_two_pixel_rows_per_line(monkeypatch):
    monkeypatch.setenv("COLORTERM", "truecolor")
    palette = {"A": (1, 2, 3), "B": (4, 5, 6)}
    style = Style(TtyBuffer(), enabled=True)
    lines = pixel_art(["AB.", "AA."], palette, style)
    assert len(lines) == 1
    plain = __import__("re").sub(r"\x1b\[[0-9;]*m", "", lines[0])
    assert plain == "█▀ "
    assert "38;2;4;5;6;48;2;1;2;3" in lines[0]
    monkeypatch.setenv("COLORTERM", "")
    assert "38;5;" in pixel_art(["A"], palette, Style(TtyBuffer(), enabled=True))[0]


def test_listener_sees_run_timeline_and_errors_never_break_the_run(tmp_path):
    (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"read_file","args":{"path":"hello.txt"}}</tool>',
            "<final>done</final>",
        ],
    )
    events = []

    def listener(event, payload):
        events.append(event)
        raise RuntimeError("ui bug")

    agent.event_listener = listener
    assert agent.ask("read it") == "done"
    for expected in ("run_started", "model_requested", "tool_started", "tool_executed", "run_finished"):
        assert expected in events
    assert events.index("tool_started") < events.index("tool_executed")


def test_run_renderer_prints_tool_lines_and_summary(tmp_path):
    (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"read_file","args":{"path":"hello.txt"}}</tool>',
            '<tool>{"name":"read_file","args":{"path":"missing.txt"}}</tool>',
            "<final>done</final>",
        ],
    )
    stream = io.StringIO()
    agent.event_listener = RunRenderer(stream=stream, max_steps=agent.max_steps)

    assert agent.ask("read") == "done"
    output = stream.getvalue()
    lines = [line for line in output.splitlines() if "read_file" in line]
    assert len(lines) == 2
    assert "hello.txt" in lines[0] and "ok" in lines[0]
    assert "missing.txt" in lines[1] and " x " in lines[1]
    assert "2 tools" in output
    # 非终端不画动画、不输出颜色码。
    assert "\x1b[" not in output and "\r" not in output


def test_run_renderer_prints_git_control_warning(monkeypatch):
    stream = io.StringIO()
    renderer = RunRenderer(stream=stream)
    monkeypatch.setattr(renderer, "_width", lambda: 70)
    renderer.on_tool_executed({
        "name": "run_shell",
        "git_control_changes": ["modified:.git/config", "created:.git/hooks/pre-commit"],
    })
    tool_line, warning = stream.getvalue().splitlines()
    assert "run_shell" in tool_line
    assert warning.startswith("    ! changed git control files: modified:.git/config, created:")
    assert warning.endswith("...")
    assert len(warning) == 70
