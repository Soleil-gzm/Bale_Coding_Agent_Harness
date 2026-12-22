"""终端呈现层：颜色、进度动画、运行中的工具时间线。

只用标准库和 ANSI 转义码，保持 bale 零依赖。
颜色只在真终端里打开；NO_COLOR、管道、测试捕获时一律输出纯文本，
所以对外的字符串内容和以前一致。

运行过程（思考中、调了哪些工具）写到 stderr，最终答案仍走 stdout，
这样 `bale "..." > answer.txt` 只会拿到答案。
"""

import os
import shutil
import sys
import threading
import time

from .workspace import middle

_CODES = {
    "bold": "1",
    "dim": "2",
    "accent": "36",
    "green": "32",
    "red": "31",
    "yellow": "33",
}

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
TARGET_COLUMN = 40

# 每个工具在时间线里展示哪个参数最有信息量。
TOOL_TARGET_KEYS = {
    "list_files": ("path",),
    "read_file": ("path",),
    "search": ("pattern", "path"),
    "run_shell": ("command",),
    "write_file": ("path",),
    "patch_file": ("path",),
    "delegate": ("task",),
    "tool_search": ("query",),
}


def color_enabled(stream):
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except Exception:  # noqa: BLE001
        return False


def _supports_unicode(stream):
    encoding = (getattr(stream, "encoding", None) or "").lower()
    return "utf" in encoding


def _supports_truecolor():
    return os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")


def _xterm256(rgb):
    """24 位色就近落到 xterm 256 色：6×6×6 色块和 24 级灰里挑离得最近的。"""
    levels = (0, 95, 135, 175, 215, 255)

    def nearest(value):
        return min(range(6), key=lambda i: abs(levels[i] - value))

    r, g, b = (nearest(v) for v in rgb)
    cube = (levels[r], levels[g], levels[b])
    gray_index = max(0, min(23, round((sum(rgb) / 3 - 8) / 10)))
    gray = (8 + gray_index * 10,) * 3

    def dist(c):
        return sum((x - y) ** 2 for x, y in zip(c, rgb))

    if dist(gray) < dist(cube):
        return 232 + gray_index
    return 16 + 36 * r + 6 * g + b


class Style:
    """按输出流决定要不要上色；关掉时每个方法都原样返回文本。"""

    def __init__(self, stream=None, enabled=None):
        self.stream = stream if stream is not None else sys.stdout
        self.enabled = color_enabled(self.stream) if enabled is None else enabled
        self.unicode = _supports_unicode(self.stream)
        self.truecolor = _supports_truecolor()

    def paint(self, text, *names):
        if not self.enabled or not text:
            return text
        codes = ";".join(_CODES[name] for name in names)
        return f"\x1b[{codes}m{text}\x1b[0m"

    def bold(self, text):
        return self.paint(text, "bold")

    def dim(self, text):
        return self.paint(text, "dim")

    def accent(self, text):
        return self.paint(text, "accent")

    def green(self, text):
        return self.paint(text, "green")

    def red(self, text):
        return self.paint(text, "red")

    def yellow(self, text):
        return self.paint(text, "yellow")

    def symbol(self, fancy, plain):
        return fancy if self.unicode else plain

    def rgb(self, text, fg=None, bg=None):
        """按 RGB 上前景/背景色；终端不报 truecolor 时退到最接近的 256 色。"""
        if not self.enabled or not text or (fg is None and bg is None):
            return text
        codes = []
        for base, color in ((38, fg), (48, bg)):
            if color is None:
                continue
            if self.truecolor:
                codes.append(f"{base};2;{color[0]};{color[1]};{color[2]}")
            else:
                codes.append(f"{base};5;{_xterm256(color)}")
        return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"

    def prompt(self, text):
        """给 input() 用的提示符：颜色码包在 \\001/\\002 里，readline 才不会算错光标位置。"""
        if not self.enabled:
            return text
        return f"\001\x1b[{_CODES['accent']};{_CODES['bold']}m\002{text}\001\x1b[0m\002"


def pixel_art(rows, palette, style):
    """把像素格子画成终端里的半格字符：一个字符格上下各装一个像素，16×16 画成 16 列 × 8 行。

    上下都有颜色用 `▀`（前景是上、背景是下），只有一个有颜色用 `▀`/`▄` 加前景，
    都透明就是空格，透出终端自己的底色。同色相邻的格子合成一段，少发转义码。
    """
    width = max(len(row) for row in rows)
    grid = [row.ljust(width, ".") for row in rows]
    if len(grid) % 2:
        grid.append("." * width)
    lines = []
    for top, bottom in zip(grid[0::2], grid[1::2]):
        runs = []  # [(glyph, fg, bg, count)]
        for a, b in zip(top, bottom):
            up, down = palette.get(a), palette.get(b)
            if up and down:
                cell = ("█", up, None) if up == down else ("▀", up, down)
            elif up:
                cell = ("▀", up, None)
            elif down:
                cell = ("▄", down, None)
            else:
                cell = (" ", None, None)
            if runs and runs[-1][:3] == cell:
                runs[-1] = (*cell, runs[-1][3] + 1)
            else:
                runs.append((*cell, 1))
        lines.append("".join(style.rgb(glyph * count, fg, bg) for glyph, fg, bg, count in runs))
    return lines


def format_duration(seconds):
    if seconds < 1:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m{rest:02d}s"


def tool_target(name, args):
    """把工具参数压成一行短描述，例如 read_file 只展示路径。"""
    if not isinstance(args, dict) or not args:
        return ""
    keys = TOOL_TARGET_KEYS.get(name)
    if keys:
        parts = [str(args[key]) for key in keys if args.get(key) not in (None, "")]
    else:
        parts = [str(value) for value in args.values() if isinstance(value, (str, int, float))][:1]
    return " ".join(" ".join(part.split()) for part in parts)


def _truncate_end(text, limit, style):
    if len(text) <= limit:
        return text
    ellipsis = style.symbol("…", "...")
    return text[: max(0, limit - len(ellipsis))] + ellipsis


def _first_line(text):
    for line in str(text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


class Spinner:
    """后台线程里刷新一行 `⠋ thinking  2.3s`；非终端时什么都不做。"""

    def __init__(self, stream, style, interval=0.08):
        self.stream = stream
        self.style = style
        self.interval = interval
        self._label = ""
        self._started_at = 0.0
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    @property
    def active(self):
        return self._thread is not None

    def start(self, label):
        self.stop()
        if not self.style.enabled:
            return
        self._label = label
        self._started_at = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        thread = self._thread
        if thread is None:
            return
        self._stop.set()
        thread.join()
        self._thread = None
        with self._lock:
            self.stream.write("\r\x1b[2K")
            self.stream.flush()

    def _run(self):
        frames = SPINNER_FRAMES if self.style.unicode else "|/-\\"
        index = 0
        while not self._stop.is_set():
            elapsed = format_duration(time.monotonic() - self._started_at)
            frame = self.style.accent(frames[index % len(frames)])
            line = f"\r\x1b[2K  {frame} {self._label}  {self.style.dim(elapsed)}"
            with self._lock:
                self.stream.write(line)
                self.stream.flush()
            index += 1
            self._stop.wait(self.interval)


class RunRenderer:
    """把 agent 的运行事件画成时间线。

    用法：`agent.event_listener = RunRenderer(max_steps=agent.max_steps)`。
    它只读事件、只写终端，任何异常都由 runtime 吞掉，不会影响 agent 本身。
    """

    def __init__(self, stream=None, max_steps=None, style=None):
        self.stream = stream if stream is not None else sys.stderr
        self.style = style or Style(self.stream)
        self.max_steps = max_steps
        self.spinner = Spinner(self.stream, self.style)
        self.tool_steps = 0
        self.tool_count = 0
        self.tool_started_at = None

    def __call__(self, event, payload):
        handler = getattr(self, f"on_{event}", None)
        if handler is not None:
            handler(payload or {})

    def _width(self):
        return shutil.get_terminal_size((80, 20)).columns

    def _write(self, line):
        self.spinner.stop()
        self.stream.write(line + "\n")
        self.stream.flush()

    def _step_label(self):
        if not self.max_steps:
            return ""
        return self.style.dim(f"· step {min(self.tool_steps + 1, self.max_steps)}/{self.max_steps}")

    def close(self):
        self.spinner.stop()

    def on_run_started(self, payload):
        self.tool_steps = 0
        self.tool_count = 0

    def on_model_requested(self, payload):
        self.tool_steps = int(payload.get("tool_steps") or self.tool_steps)
        if payload.get("purpose") == "finalization":
            label = "wrapping up"
        else:
            label = f"thinking {self._step_label()}".strip()
        self.spinner.start(label)

    def on_model_parsed(self, payload):
        self.spinner.stop()

    def on_model_failed(self, payload):
        self.spinner.stop()

    def on_approval_requested(self, payload):
        # 审批要读键盘，先把动画停掉，免得覆盖提示符。
        self.spinner.stop()

    def on_tool_started(self, payload):
        self.tool_started_at = time.monotonic()
        name = payload.get("name", "")
        target = tool_target(name, payload.get("args"))
        label = f"{self.style.bold(name)} {self.style.dim(middle(target, 48))}".rstrip()
        self.spinner.start(label)

    def on_tool_executed(self, payload):
        self.tool_count += 1
        name = str(payload.get("name", ""))
        status = payload.get("tool_status", "ok")
        error_code = payload.get("tool_error_code", "")
        duration = format_duration((payload.get("duration_ms") or 0) / 1000)

        if status == "ok":
            mark, tone, note = self.style.symbol("✓", "ok"), self.style.green, ""
        elif status == "partial_success":
            mark, tone, note = self.style.symbol("◐", "~"), self.style.yellow, "partial"
        elif error_code in ("approval_denied", "approval_timeout"):
            mark, tone = self.style.symbol("⊘", "-"), self.style.yellow
            note = "timed out" if error_code == "approval_timeout" else "denied"
        else:
            mark, tone = self.style.symbol("✗", "x"), self.style.red
            note = _first_line(payload.get("result")).removeprefix("error: ")
            note = note.removeprefix(f"invalid arguments for {name}: ").removeprefix(f"tool {name} failed: ")

        bullet = self.style.accent(self.style.symbol("●", "*"))
        # 名字列固定宽度，目标按终端宽度截断，状态贴在最后。
        name_col = name.ljust(10)
        # 状态列位置固定（目标列最多 TARGET_COLUMN 宽），失败原因跟在后面、按剩余宽度截断。
        width = self._width()
        fixed = len("  * ") + len(name_col) + 1 + 1 + len(mark) + 2 + len(duration)
        room = max(12, min(TARGET_COLUMN, width - fixed - 1))
        target = middle(tool_target(name, payload.get("args")), room)
        if note:
            # 失败原因放不下时，先借用目标列右侧的空白，宁可这一行不对齐也要把原因说全。
            shortfall = len(note) - (width - fixed - room - 3)
            if shortfall > 0:
                room -= min(shortfall, room - len(target))
        line = f"  {bullet} {self.style.bold(name_col)} {target.ljust(room)} {tone(mark)}  {self.style.dim(duration)}"
        note_room = width - fixed - room - 3
        if note and note_room >= 8:
            line += "  " + tone(_truncate_end(note, note_room, self.style))
        self._write(line.rstrip())
        if changes := payload.get("git_control_changes"):
            mark = self.style.symbol("⚠", "!")
            warning = f"    {mark} changed git control files: " + ", ".join(changes)
            self._write(self.style.yellow(_truncate_end(warning, width, self.style)))

    def on_run_finished(self, payload):
        self.spinner.stop()
        seconds = (payload.get("run_duration_ms") or 0) / 1000
        tools = f"{self.tool_count} tool{'s' if self.tool_count != 1 else ''}"
        rule = self.style.symbol("─", "-")
        stop = payload.get("stop_reason") or ""
        parts = [tools, format_duration(seconds)]
        if payload.get("status") not in (None, "completed") and stop:
            parts.append(stop.replace("_", " "))
        self._write(self.style.dim(f"  {rule} " + " · ".join(parts)))
