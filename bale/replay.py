"""bale replay <run_id>：只用运行工件复核一次运行，不调模型。

做三件事：
1. 校验 trace 引用的每个 blob（prompt、模型原始输出）都在，而且内容和 hash 对得上；
2. 用当前代码的解析器重新解析每一步的原始输出，和当时记录的结果比对。
   改了解析器以后拿旧运行回放，就能看出行为有没有变；
3. 只从 trace 重新算出 report 里的关键字段，和 report.json 比对。
   两者对不上，说明 trace 漏记了事件，或者 report 写错了。

    bale replay <run_id>              # 复核，有差异时退出码为 1
    bale replay <run_id> --step 2     # 打印第 2 次模型调用的 prompt 和原始输出
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .run_store import RunStore
from .runtime import Bale
from .task_state import STATUS_COMPLETED, STATUS_FAILED, STATUS_STOPPED

STATUS_BY_STOP_REASON = {
    "final_answer_returned": STATUS_COMPLETED,
    "model_error": STATUS_FAILED,
}


def load_run(run_store, run_id):
    trace_path = run_store.trace_path(run_id)
    if not trace_path.exists():
        raise FileNotFoundError(f"no trace for run {run_id} under {run_store.root}")
    events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    report_path = run_store.report_path(run_id)
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
    return events, report


def model_steps(events):
    """每次模型调用一条：把 model_requested 和随后的 model_parsed / model_failed 配对。"""
    steps = []
    for event in events:
        if event.get("event") == "model_requested":
            steps.append({"requested": event, "result": None})
        elif event.get("event") in ("model_parsed", "model_failed") and steps and steps[-1]["result"] is None:
            steps[-1]["result"] = event
    return steps


def check_blobs(run_store, run_id, events):
    problems = []
    for event in events:
        for key in ("prompt_sha256", "raw_sha256"):
            digest = event.get(key)
            if not digest:
                continue
            path = run_store.blob_path(run_id, digest)
            if not path.exists():
                problems.append(f"missing blob {key}={digest[:12]} ({event.get('event')})")
                continue
            actual = hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
            if actual != digest:
                problems.append(f"blob {digest[:12]} content does not match its hash")
    return problems


def reparse(raw, tool_protocol):
    if tool_protocol == "native":
        return Bale.parse_native(json.loads(raw))
    return Bale.parse(raw)


def check_parsing(run_store, run_id, events):
    problems = []
    for index, step in enumerate(model_steps(events), start=1):
        result = step["result"] or {}
        if result.get("event") != "model_parsed" or not result.get("raw_sha256"):
            continue
        path = run_store.blob_path(run_id, result["raw_sha256"])
        if not path.exists():
            continue
        kind, _ = reparse(path.read_text(encoding="utf-8"), result.get("tool_protocol", "text"))
        if kind != result.get("kind"):
            problems.append(f"step {index}: recorded kind={result.get('kind')} but the current parser says {kind}")
    return problems


def report_from_trace(events):
    """只用 trace 重算 report 里能从事件推出来的字段。"""
    finished = next((event for event in reversed(events) if event.get("event") == "run_finished"), {})
    stop_reason = finished.get("stop_reason", "")
    return {
        "stop_reason": stop_reason,
        "status": finished.get("status") or STATUS_BY_STOP_REASON.get(stop_reason, STATUS_STOPPED),
        "final_answer": finished.get("final_answer", ""),
        "tool_steps": sum(1 for event in events if event.get("event") == "tool_executed"),
        "attempts": sum(1 for event in events if event.get("event") == "model_requested"),
    }


def diff_report(recomputed, report):
    if report is None:
        return ["report.json is missing"]
    problems = []
    for key, value in recomputed.items():
        if report.get(key) != value:
            problems.append(f"report.{key}={report.get(key)!r} but trace gives {value!r}")
    return problems


def replay(run_store, run_id):
    events, report = load_run(run_store, run_id)
    recomputed = report_from_trace(events)
    problems = {
        "blobs": check_blobs(run_store, run_id, events),
        "parsing": check_parsing(run_store, run_id, events),
        "report": diff_report(recomputed, report),
    }
    return {
        "run_id": run_id,
        "events": len(events),
        "model_steps": len(model_steps(events)),
        "recomputed_report": recomputed,
        "problems": problems,
        "ok": not any(problems.values()),
    }


def show_step(run_store, run_id, step_number):
    events, _ = load_run(run_store, run_id)
    steps = model_steps(events)
    if not 1 <= step_number <= len(steps):
        raise ValueError(f"run has {len(steps)} model steps; step {step_number} does not exist")
    step = steps[step_number - 1]
    lines = [f"== step {step_number} prompt ({step['requested'].get('purpose', 'action')})"]
    lines.append(run_store.load_blob(run_id, step["requested"]["prompt_sha256"]))
    result = step["result"] or {}
    if result.get("raw_sha256"):
        lines += [f"== step {step_number} raw output (parsed as {result.get('kind')})", run_store.load_blob(run_id, result["raw_sha256"])]
    elif result.get("event") == "model_failed":
        lines += [f"== step {step_number} model failed", str(result.get("error", ""))]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bale replay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_id")
    parser.add_argument("--cwd", default=".", help="Workspace whose .bale/runs holds the run.")
    parser.add_argument("--step", type=int, default=None, help="Print the prompt and raw output of one model step.")
    args = parser.parse_args(argv)
    run_store = RunStore(Path(args.cwd) / ".bale" / "runs")
    try:
        if args.step is not None:
            print(show_step(run_store, args.run_id, args.step))
            return 0
        result = replay(run_store, args.run_id)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"run {result['run_id']}: {result['events']} events, {result['model_steps']} model steps")
    for area, problems in result["problems"].items():
        print(f"- {area}: {'ok' if not problems else f'{len(problems)} problem(s)'}")
        for problem in problems:
            print(f"    {problem}")
    return 0 if result["ok"] else 1
