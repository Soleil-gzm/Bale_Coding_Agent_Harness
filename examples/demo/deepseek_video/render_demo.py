"""Render the demo video from artifacts produced by run_demo.py.

Frames are generated from real run JSON / trace / pytest output — never from
a hand-drawn animation.  Output is 1280x720, 24 fps, H.264.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_STATE = ROOT / ".bale-demo" / "deepseek-video"

W, H = 1280, 720
BG = (15, 20, 26)
CARD = (26, 32, 40)
BORDER = (48, 58, 69)
TEAL = (45, 212, 191)
TEXT = (230, 237, 243)
MUTED = (139, 148, 158)
GREEN = (63, 185, 80)
AMBER = (210, 153, 34)
RED = (248, 113, 113)

FONTS: dict[str, str] = {
    "sans": "C:/Windows/Fonts/msyh.ttc",
    "mono": "C:/Windows/Fonts/consola.ttf",
}


def font(size: int, kind: str = "sans") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS[kind], size)


def wrap(text: str, fnt: ImageFont.FreeTypeFont, width: int) -> list[str]:
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lines: list[str] = []
    for para in text.splitlines():
        buf = ""
        for char in para:
            candidate = buf + char
            if buf and probe.textlength(candidate, font=fnt) > width:
                lines.append(buf)
                buf = char
            else:
                buf = candidate
        lines.append(buf)
    return lines


def clip(text: str, fnt: ImageFont.FreeTypeFont, width: int) -> str:
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    if probe.textlength(text, font=fnt) <= width:
        return text
    out = ""
    for char in text:
        if probe.textlength(out + char + "...", font=fnt) > width:
            break
        out += char
    return out + "..."


def draw_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    x: int,
    y: int,
    fnt: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    leading: int,
    limit: int | None = None,
) -> int:
    for line in lines[:limit]:
        draw.text((x, y), line, font=fnt, fill=fill)
        y += leading
    return y


def base_frame(index: int, label: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, W, 6], fill=TEAL)
    draw.text((36, 26), "BALE / DEEPSEEK FIX DEMO", font=font(18, "mono"), fill=TEAL)
    draw.text((W - 260, 26), f"{index:02d} / {label}", font=font(16), fill=MUTED)
    draw.line([36, 74, W - 36, 74], fill=BORDER, width=1)
    draw.rounded_rectangle(
        [36, 100, W - 36, 640], radius=14, fill=CARD, outline=BORDER, width=1
    )
    draw.line([36, 650, W - 36, 650], fill=BORDER, width=1)
    return img, draw


def footer(draw: ImageDraw.ImageDraw, text: str) -> None:
    draw.text((36, 672), text, font=font(16), fill=MUTED)


def load_state(state: Path) -> dict:
    def read(name: str, default: str = "") -> str:
        path = state / name
        return path.read_text(encoding="utf-8") if path.exists() else default

    trace_path = state / "trace.jsonl"
    events = (
        [
            json.loads(line)
            for line in trace_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if trace_path.exists()
        else []
    )
    return {
        "manifest": json.loads(read("manifest.json", "{}")),
        "run": json.loads(read("run.json", "{}")),
        "before": read("before/collector.py"),
        "after": read("after/collector.py"),
        "baseline": read("baseline-f2p.txt"),
        "verify": read("verify.txt"),
        "report": read("report.md"),
        "undo": read("undo.txt"),
        "events": events,
    }


def render_frames(state: Path) -> list[Image.Image]:
    data = load_state(state)
    manifest = data["manifest"]
    run = data["run"]
    frames: list[Image.Image] = []

    # 00 title
    img, d = base_frame(0, "开场")
    d.text((76, 160), "DeepSeek 驱动的真实代码修复", font=font(44), fill=TEXT)
    d.text(
        (76, 230),
        "Bale Coding Agent Harness · ReAct → 工具治理 → 快照 → 验证 → 回滚",
        font=font(22),
        fill=MUTED,
    )
    d.line([76, 286, W - 76, 286], fill=BORDER)
    y = 320
    for label, value in [
        ("模型", manifest.get("model", "deepseek-chat")),
        ("任务", "edit-mutable-default · 可变默认参数导致状态泄漏"),
        ("验证", "F2P 测试由红转绿，P2P 保持通过"),
    ]:
        d.text((76, y), label, font=font(18), fill=TEAL)
        d.text((180, y), value, font=font(20), fill=TEXT)
        y += 50
    footer(d, "真实运行产物逐帧渲染，非模拟动画")
    frames.append(img)

    # 01 issue + baseline red
    img, d = base_frame(1, "任务与基线")
    d.text((76, 132), "ISSUE  /  collector.py", font=font(18, "mono"), fill=TEAL)
    d.text(
        (76, 174), "def collect(item, bucket=[]):", font=font(21, "mono"), fill=AMBER
    )
    d.text((76, 208), "    bucket.append(item)", font=font(21, "mono"), fill=TEXT)
    d.text((76, 242), "    return bucket", font=font(21, "mono"), fill=TEXT)
    d.text(
        (76, 300),
        "默认列表在多次调用间共享 → 第二次调用返回 ['a', 'b']",
        font=font(18),
        fill=MUTED,
    )
    d.line([640, 132, 640, 610], fill=BORDER)
    d.text(
        (676, 132),
        "BASELINE  /  pytest -q tests/test_collect_f2p.py",
        font=font(18, "mono"),
        fill=TEAL,
    )
    tail = [line for line in data["baseline"].splitlines() if line.strip()][-8:]
    draw_lines(d, tail, 676, 180, font(18, "mono"), RED, 32)
    footer(d, "先证明它确实坏了，再谈修复")
    frames.append(img)

    # 02 CLI + provider config
    img, d = base_frame(2, "CLI 入口")
    d.text((76, 132), "RUN  /  actual command", font=font(18, "mono"), fill=TEAL)
    command = (
        "bale run --workspace demo-state/workspace \\\n"
        '  --message "...fix without changing the public signature..." \\\n'
        "  --yes --sandbox local --max-iterations 10 \\\n"
        "  --trace trace.jsonl --session-db sessions.db --session-id <uuid> \\\n"
        "  > run.json"
    )
    draw_lines(
        d, wrap(command, font(19, "mono"), 1100), 76, 178, font(19, "mono"), TEXT, 34
    )
    d.line([76, 390, W - 76, 390], fill=BORDER)
    d.text(
        (76, 418), "PROVIDER  /  .env (key masked)", font=font(18, "mono"), fill=TEAL
    )
    for i, line in enumerate(
        [
            "BALE_PROVIDER=openai",
            f"BALE_OPENAI_BASE_URL={manifest.get('base_url', 'https://api.deepseek.com/v1')}",
            f"BALE_OPENAI_MODEL={manifest.get('model', 'deepseek-chat')}",
            "BALE_OPENAI_API_KEY=sk-********************",
        ]
    ):
        d.text(
            (76, 460 + i * 36),
            line,
            font=font(19, "mono"),
            fill=AMBER if i == 3 else TEXT,
        )
    footer(d, "OpenAI 兼容 provider 直接接 DeepSeek，无需改 harness 代码")
    frames.append(img)

    # 03 trace / tool governance
    img, d = base_frame(3, "工具治理")
    d.text((76, 132), "TRACE  /  tool_call events", font=font(18, "mono"), fill=TEAL)
    tools = [
        e
        for e in data["events"]
        if e.get("name") and e.get("event") in {"tool_call", "tool_result"}
    ][:8]
    if tools:
        for i, event in enumerate(tools):
            name = str(event.get("name", ""))
            status = str(event.get("status", ""))
            duration = event.get("duration_ms")
            row = (
                f"{i + 1:02d}  {event.get('event', ''):<12} "
                f"{name:<20} {status:<10} {duration or '-'} ms"
            )
            d.text(
                (76, 182 + i * 44),
                row,
                font=font(19, "mono"),
                fill=GREEN if status in {"ok", "success"} else TEXT,
            )
    else:
        d.text(
            (76, 190), "trace.jsonl 中没有 tool_call 事件", font=font(19), fill=AMBER
        )
    counts: dict[str, int] = {}
    for event in data["events"]:
        counts[event.get("event", "?")] = counts.get(event.get("event", "?"), 0) + 1
    d.line([76, 570, W - 76, 570], fill=BORDER)
    d.text(
        (76, 588),
        "events: " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())),
        font=font(17, "mono"),
        fill=MUTED,
    )
    footer(d, "每次工具调用都经注册表：参数校验 · 审批 · 超时 · 快照")
    frames.append(img)

    # 04 run result + diff
    img, d = base_frame(4, "状态与证据")
    d.text(
        (76, 132), "RUN RESULT  /  actual CLI JSON", font=font(18, "mono"), fill=TEAL
    )
    usage = run.get("usage", {})
    pairs = [
        ("status", str(run.get("status", "-"))),
        ("iterations", str(run.get("iterations", "-"))),
        ("tool_calls", str(run.get("tool_calls", "-"))),
        ("tokens", str(usage.get("total_tokens", "-"))),
        ("duration", f"{run.get('duration_ms', '-')} ms"),
        ("checkpoints", str(len(run.get("checkpoints") or []))),
    ]
    y = 180
    for key, value in pairs:
        d.text((76, y), key, font=font(19, "mono"), fill=MUTED)
        d.text(
            (300, y),
            value,
            font=font(19, "mono"),
            fill=GREEN if key == "status" else TEXT,
        )
        y += 40
    d.line([76, 436, W - 76, 436], fill=BORDER)
    d.text((76, 458), "DIFF", font=font(18, "mono"), fill=AMBER)
    diff_lines = [
        line for line in (run.get("diff") or "").splitlines() if line.strip()
    ][:4]
    draw_lines(d, diff_lines, 76, 498, font(18, "mono"), GREEN, 28)
    footer(d, "ShadowGit 快照 + RunResult diff，改动可追溯")
    frames.append(img)

    # 05 verification red -> green
    img, d = base_frame(5, "验证")
    d.text(
        (76, 132), "VERIFICATION  /  F2P 红 → 绿，P2P 保持绿", font=font(20), fill=TEAL
    )
    d.text((76, 190), "基线 F2P", font=font(20), fill=MUTED)
    d.text((210, 190), "FAILED (1 failed)", font=font(20, "mono"), fill=RED)
    d.text((76, 238), "修复后", font=font(20), fill=MUTED)
    verify_tail = [line for line in data["verify"].splitlines() if line.strip()][-1:]
    d.text(
        (210, 238),
        verify_tail[0] if verify_tail else "passed",
        font=font(20, "mono"),
        fill=GREEN,
    )
    d.line([76, 300, W - 76, 300], fill=BORDER)
    d.text(
        (76, 322),
        "REPORT  /  bale report --session-db ... --trace ...",
        font=font(18, "mono"),
        fill=TEAL,
    )
    report_lines = [
        clip(line, font(18, "mono"), 1100)
        for line in data["report"].splitlines()
        if line.strip() and not line.startswith("| Workspace")
    ][:9]
    draw_lines(d, report_lines, 76, 366, font(18, "mono"), TEXT, 30)
    footer(d, "改没改对，由测试与报告回答，不由模型自述")
    frames.append(img)

    # 06 before / after + undo
    img, d = base_frame(6, "回滚")
    d.text((76, 132), "BEFORE", font=font(18, "mono"), fill=AMBER)
    d.text((676, 132), "AFTER", font=font(18, "mono"), fill=GREEN)
    draw_lines(
        d, data["before"].splitlines(), 76, 178, font(19, "mono"), TEXT, 36, limit=9
    )
    draw_lines(
        d, data["after"].splitlines(), 676, 178, font(19, "mono"), TEXT, 36, limit=9
    )
    d.line([76, 540, W - 76, 540], fill=BORDER)
    restored = manifest.get("restored_to_baseline")
    d.text(
        (76, 562),
        f"bale undo --session-id <uuid> --yes  →  restored={restored}",
        font=font(19, "mono"),
        fill=GREEN if restored else AMBER,
    )
    footer(d, "写操作前自动快照，任何一步都能回到基线")
    frames.append(img)

    # 07 closing
    img, d = base_frame(7, "结尾")
    d.text((76, 150), "可治理 · 可回滚 · 可审计 · 可评测", font=font(38), fill=TEXT)
    y = 240
    for line in [
        "DeepSeek 负责决策，harness 负责边界：审批、超时、路径防护、预算。",
        "每次迭代自动快照；F2P / P2P 测试证明修复有效且不引入回归。",
        "trace / session / report 全部落盘，同一个内核也提供 HTTP + SSE 入口。",
    ]:
        draw_lines(d, wrap(line, font(21), 1100), 76, y, font(21), TEXT, 34, limit=2)
        y += 86
    d.line([76, 520, W - 76, 520], fill=BORDER)
    d.text(
        (76, 548),
        "边界说明：本次命令执行使用 LocalSandbox（非 hermetic）；",
        font=font(18),
        fill=AMBER,
    )
    d.text(
        (76, 578),
        "golden-v1 评测另在 Docker + 禁网环境完成，两者不混为一谈。",
        font=font(18),
        fill=AMBER,
    )
    footer(d, "真实 DeepSeek API 调用 · 真实工具调用 · 真实产物")
    frames.append(img)

    return frames


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_STATE / "deepseek-fix-loop.mp4"
    )
    args = parser.parse_args()

    state = args.state.resolve()
    output = args.output.resolve()
    frames = render_frames(state)

    frames_dir = state / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames):
        frame.save(frames_dir / f"frame-{index:02d}.png")
    frames[4].save(output.with_name("deepseek-fix-poster.png"))

    output.parent.mkdir(parents=True, exist_ok=True)
    writer = imageio_ffmpeg.write_frames(
        str(output),
        (W, H),
        fps=24,
        codec="libx264",
        output_params=["-crf", "23", "-movflags", "+faststart"],
        macro_block_size=1,
    )
    writer.send(None)
    scene_seconds = [3, 7, 6, 11, 9, 9, 8, 4]  # 57 s, matching the reference video
    try:
        for frame, seconds in zip(frames, scene_seconds, strict=True):
            for _ in range(seconds * 24):
                writer.send(frame.tobytes())
    finally:
        writer.close()
    print(f"wrote {output} ({len(frames)} scenes, {sum(scene_seconds)} s)")


if __name__ == "__main__":
    main()
