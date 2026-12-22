"""真实模型评测。

和 evaluator.py 里的固定 benchmark 分开：那边用脚本假模型守 runtime 契约，
这里接真实模型，回答"harness 在真实模型上表现怎样"：

- pass@1：每道题各跑 repeat 次，取平均通过率；
- 格式错误率：模型输出解析失败（runtime 要求重试）的次数 / 模型调用次数；
- token 与缓存：provider 返回的 usage 里有缓存命中字段时，统计命中占比；
- 失败归因：每次失败归到一个原因，方便对照 trace 排查。

所有数字都从运行工件（trace.jsonl、report.json）里算出来，不依赖内存状态，
所以拿到别人的运行目录也能重算。
"""

import json
from datetime import datetime
from pathlib import Path

from .evaluator import BenchmarkEvaluator
from .provenance import call_cost

DEFAULT_REAL_BENCHMARK_PATH = Path("benchmarks/real_tasks.json")

FAILURE_ATTRIBUTIONS = (
    "model_error",
    "format_error_loop",
    "step_limit",
    "wrong_or_incomplete_edit",
    "missing_artifact",
    "budget_exceeded",
    "other",
)


def load_trace(run_dir):
    path = Path(run_dir) / "trace.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def trace_metrics(events, model=""):
    """从一次运行的 trace 里数出模型调用、格式错误、token、花费和工具拒绝。

    花费按每次调用的时间判断高峰价；model 不在价目表里时记 None。
    """
    metrics = {
        "cost_usd": 0.0 if model else None,
        "model_calls": 0,
        "format_errors": 0,
        "model_failures": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "usage_reported_calls": 0,
        "cache_reported_calls": 0,
        "tool_calls": 0,
        "tool_error_codes": {},
        "delegate_calls": 0,
        "stop_reason": "",
    }
    for event in events:
        name = event.get("event")
        if name == "model_parsed":
            metrics["model_calls"] += 1
            if event.get("kind") == "retry":
                metrics["format_errors"] += 1
            usage = event.get("completion_metadata") or {}
            if usage.get("input_tokens") is not None:
                metrics["usage_reported_calls"] += 1
            metrics["input_tokens"] += _int(usage.get("input_tokens"))
            metrics["output_tokens"] += _int(usage.get("output_tokens"))
            if "cached_tokens" in usage:
                metrics["cache_reported_calls"] += 1
                metrics["cached_tokens"] += _int(usage.get("cached_tokens"))
            if metrics["cost_usd"] is not None and usage.get("input_tokens") is not None:
                when = datetime.fromisoformat(event["created_at"]) if event.get("created_at") else None
                cost = call_cost(model, usage.get("input_tokens"), usage.get("cached_tokens"), usage.get("output_tokens"), when)
                metrics["cost_usd"] = None if cost is None else metrics["cost_usd"] + cost
        elif name == "model_failed":
            metrics["model_calls"] += 1
            metrics["model_failures"] += 1
        elif name == "tool_executed":
            metrics["tool_calls"] += 1
            if event.get("name") == "delegate":
                metrics["delegate_calls"] += 1
            code = str(event.get("tool_error_code") or "")
            if code:
                metrics["tool_error_codes"][code] = metrics["tool_error_codes"].get(code, 0) + 1
        elif name == "run_finished":
            metrics["stop_reason"] = str(event.get("stop_reason") or "")
    return metrics


# 子 agent 的调用也花 token，合进父运行才能和不开 delegate 的配置公平比。
_CHILD_SUMMED_KEYS = (
    "model_calls", "format_errors", "model_failures", "input_tokens", "output_tokens",
    "cached_tokens", "usage_reported_calls", "cache_reported_calls", "tool_calls",
)
_CHILD_SPLIT_KEYS = ("model_calls", "input_tokens", "output_tokens", "cached_tokens")


def run_metrics(run_dir, model=""):
    """父运行的 trace 指标，加上它委派出去的子运行（同一个 runs 目录下，按 child_run_id 找）。"""
    run_dir = Path(run_dir)
    events = load_trace(run_dir)
    metrics = trace_metrics(events, model=model)
    child_ids = list(dict.fromkeys(
        str(event["child_run_id"])
        for event in events
        if event.get("event") == "tool_executed" and event.get("child_run_id")
    ))
    # 合并后的总数用来算总花费；child_* 单独留一份，才看得出父 agent 自己的 token 有没有变少。
    metrics["child_runs"] = len(child_ids)
    for key in _CHILD_SPLIT_KEYS:
        metrics[f"child_{key}"] = 0
    metrics["child_cost_usd"] = 0.0 if model else None
    for child_id in child_ids:
        child = trace_metrics(load_trace(run_dir.parent / child_id), model=model)
        for key in _CHILD_SPLIT_KEYS:
            metrics[f"child_{key}"] += child[key]
        for key in _CHILD_SUMMED_KEYS:
            metrics[key] += child[key]
        for key in ("cost_usd", "child_cost_usd"):
            if metrics[key] is not None:
                metrics[key] = None if child["cost_usd"] is None else metrics[key] + child["cost_usd"]
    return metrics


def attribute_failure(row, metrics):
    if row.get("passed"):
        return None
    stop_reason = metrics.get("stop_reason") or row.get("stop_reason")
    if stop_reason == "model_error":
        return "model_error"
    if stop_reason == "retry_limit_reached":
        return "format_error_loop"
    if stop_reason == "step_limit_reached":
        return "step_limit"
    if not row.get("expected_artifact_exists"):
        return "missing_artifact"
    if not row.get("within_budget"):
        return "budget_exceeded"
    if not row.get("verifier_passed"):
        return "wrong_or_incomplete_edit"
    return "other"


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def summarize_real_rows(rows):
    total = len(rows)
    passed = sum(1 for row in rows if row["passed"])
    totals = {key: sum(row["metrics"][key] for row in rows) for key in (
        "model_calls", "format_errors", "model_failures", "input_tokens", "output_tokens",
        "cached_tokens", "usage_reported_calls", "cache_reported_calls", "tool_calls",
    )}
    for key in ("delegate_calls", "child_runs", *(f"child_{key}" for key in _CHILD_SPLIT_KEYS)):
        totals[key] = sum(row["metrics"].get(key, 0) for row in rows)
    child_costs = [row["metrics"].get("child_cost_usd", 0.0) for row in rows]
    totals["child_cost_usd"] = round(sum(child_costs), 6) if child_costs and None not in child_costs else None
    attributions = {}
    for row in rows:
        if row["failure_attribution"]:
            attributions[row["failure_attribution"]] = attributions.get(row["failure_attribution"], 0) + 1
    per_task = {}
    for row in rows:
        entry = per_task.setdefault(row["id"], {"runs": 0, "passed": 0})
        entry["runs"] += 1
        entry["passed"] += int(row["passed"])
    costs = [row["metrics"].get("cost_usd") for row in rows]
    cost = round(sum(costs), 6) if costs and None not in costs else None
    return {
        "runs": total,
        "passed": passed,
        "pass_at_1": _ratio(passed, total),
        "cost_usd": cost,
        # 失败的运行也花了钱，所以按"总花费 / 成功次数"算。
        "cost_per_passed_run_usd": round(cost / passed, 6) if cost is not None and passed else None,
        "format_error_rate": _ratio(totals["format_errors"], totals["model_calls"]),
        # 只在 provider 报告了缓存字段时才算命中率，否则是 None，表示"没测到"而不是 0。
        "cache_hit_token_ratio": _ratio(totals["cached_tokens"], totals["input_tokens"]) if totals["cache_reported_calls"] else None,
        "avg_tool_steps": _ratio(sum(row["tool_steps"] for row in rows), total),
        "avg_model_calls": _ratio(totals["model_calls"], total),
        "totals": totals,
        "failure_attributions": attributions,
        "per_task": per_task,
    }


def run_real_eval(
    model_client_factory,
    benchmark_path=DEFAULT_REAL_BENCHMARK_PATH,
    repeat=1,
    label="",
    max_new_tokens=1024,
    agent_kwargs=None,
    workspace_root=None,
    artifact_path=None,
    task_ids=None,
    model="",
    extra_tools=(),
):
    """每道题跑 repeat 次，返回带逐次明细和汇总的评测结果。

    extra_tools 追加到每道题的 allowed_tools 里（例如 delegate），用来做开 / 关某个工具的对照，
    不用改任务文件，任务集哈希也不变。
    """
    extra_tools = tuple(extra_tools or ())
    rows = []
    for attempt in range(int(repeat)):
        evaluator = BenchmarkEvaluator(
            benchmark_path=benchmark_path,
            workspace_root=None if workspace_root is None else Path(workspace_root) / f"repeat_{attempt}",
            model_name=label or "real-model",
            model_version="",
            max_new_tokens=max_new_tokens,
            model_client_factory=model_client_factory,
            agent_kwargs=agent_kwargs,
        )
        tasks = evaluator.load()["tasks"]
        for task in tasks:
            if task_ids and task["id"] not in task_ids:
                continue
            if extra_tools:
                task = {**task, "allowed_tools": [*task["allowed_tools"], *(t for t in extra_tools if t not in task["allowed_tools"])]}
            row = evaluator.run_task(task)
            run_dir = evaluator.workspace_root / row["run_dir_relpath"]
            metrics = run_metrics(run_dir, model=model)
            rows.append(
                {
                    "id": row["id"],
                    "category": row["category"],
                    "repeat": attempt,
                    "passed": bool(row["passed"]),
                    "failure_attribution": attribute_failure(row, metrics),
                    "stop_reason": row["stop_reason"],
                    "tool_steps": row["tool_steps"],
                    "attempts": row["attempts"],
                    "verifier_stderr": str(row["verifier_stderr"])[-500:],
                    "final_answer": str(row["final_answer"])[:500],
                    "run_dir": str(run_dir),
                    "metrics": metrics,
                }
            )
    result = {
        "label": label,
        "benchmark": str(benchmark_path),
        "repeat": int(repeat),
        "max_new_tokens": int(max_new_tokens),
        "agent_kwargs": dict(agent_kwargs or {}),
        "extra_tools": list(extra_tools),
        "summary": summarize_real_rows(rows),
        "rows": rows,
    }
    if artifact_path:
        artifact_path = Path(artifact_path)
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def _pct(value):
    return "n/a" if value is None else f"{value * 100:.1f}%"


def render_real_eval_markdown(results):
    """把一组或多组评测结果（例如文本协议 vs 原生协议）渲染成对照表。"""
    lines = [
        "| label | runs | pass@1 | format error rate | cache hit tokens | avg tool steps | avg model calls | cost (USD) | failures |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for result in results:
        summary = result["summary"]
        failures = ", ".join(f"{key}={value}" for key, value in sorted(summary["failure_attributions"].items())) or "-"
        label = result.get("label") or (result.get("config") or {}).get("label") or "-"
        cost = summary.get("cost_usd")
        lines.append(
            f"| {label} | {summary['runs']} | {_pct(summary['pass_at_1'])} | "
            f"{_pct(summary['format_error_rate'])} | {_pct(summary['cache_hit_token_ratio'])} | "
            f"{summary['avg_tool_steps']} | {summary['avg_model_calls']} | {'n/a' if cost is None else f'{cost:.4f}'} | {failures} |"
        )
    return "\n".join(lines)
