#!/usr/bin/env python3
"""对照组：同一个模型、同一组任务，换成 mini-swe-agent 来做。

mini-swe-agent（SWE-bench 团队的极简 agent）只有 bash 一个工具，历史不压缩、
没有记忆和审批。它在 mini-swe-agent 自己的环境里跑，bash 命令在 Docker 容器里执行：

    uv run --python 3.12 --project ~/code/mini-swe-agent --with fastapi --with orjson \\
        python scripts/run_mini_baseline.py --benchmark benchmarks/real_tasks.json --model deepseek-flash --repeat 3

（litellm 带 tools 调用时会导入它的 proxy 模块，需要额外装 fastapi 和 orjson。）

key 从 DEEPSEEK_API_KEY 读，只交给 litellm，不进容器的环境变量。
判定和 Bale 一样：verifier 通过、产物存在、模型自己提交了结果、步数不超预算。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bale.evaluation import provenance  # noqa: E402

# 容器只能挂载 colima 共享的目录（默认是家目录），所以工作区放在家目录下。
DEFAULT_WORK_ROOT = Path.home() / ".cache" / "bale-bench" / "mini"
BENCHMARKS = {
    "real_tasks.json": ("coding-tasks", "10 道小修改任务"),
    "hard_tasks.json": ("coding-tasks-hard", "8 道多文件任务"),
}


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark", default="benchmarks/real_tasks.json")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--tasks", nargs="*", default=None)
    parser.add_argument("--image", default="python:3.12-slim")
    parser.add_argument("--work-root", default=str(DEFAULT_WORK_ROOT))
    return parser


def mini_version():
    import minisweagent

    return minisweagent.__version__


def run_one(task, workspace, args, api_key):
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.config import builtin_config_dir, get_config_from_spec
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.models.litellm_model import LitellmModel

    config = get_config_from_spec(builtin_config_dir / "mini.yaml")
    model = LitellmModel(
        model_name=f"deepseek/{args.model}",
        # 和 Bale 一样关掉思考模式；api_key 直接给 litellm，不放进环境变量。
        model_kwargs={"api_key": api_key, "extra_body": {"thinking": {"type": "disabled"}}, "max_tokens": 1024},
        cost_tracking="ignore_errors",
    )
    env = DockerEnvironment(image=args.image, cwd="/work", run_args=["--rm", "-v", f"{workspace}:/work"], timeout=60)
    agent_config = {**config.get("agent", {}), "step_limit": int(task["step_budget"]), "cost_limit": 0}
    agent = DefaultAgent(model, env, **agent_config)
    started = time.time()
    try:
        exit_info = agent.run(task["prompt"])
    except Exception as exc:  # noqa: BLE001 - 对照组出错记成这一题失败，不中断整轮
        exit_info = {"exit_status": type(exc).__name__, "submission": str(exc)[:300]}
    finally:
        cleanup = getattr(env, "cleanup", None)
        if cleanup:
            cleanup()
    return agent, exit_info, time.time() - started


def usage_of(agent, model):
    calls = []
    for message in agent.messages:
        response = (message.get("extra") or {}).get("response")
        if not isinstance(response, dict):
            continue
        usage = response.get("usage") or {}
        when = datetime.fromtimestamp(message["extra"].get("timestamp", time.time()), timezone.utc)
        calls.append(
            {
                "input_tokens": usage.get("prompt_tokens"),
                "cached_tokens": usage.get("prompt_cache_hit_tokens"),
                "output_tokens": usage.get("completion_tokens"),
                "response_model": response.get("model", ""),
                "when": when,
            }
        )
    return calls


def main(argv=None):
    args = build_parser().parse_args(argv)
    api_key = os.environ.pop("DEEPSEEK_API_KEY", "") or os.environ.pop("BALE_DEEPSEEK_API_KEY", "")
    if not api_key:
        print("error: set DEEPSEEK_API_KEY", file=sys.stderr)
        return 2
    benchmark_path = Path(args.benchmark)
    tasks = json.loads(benchmark_path.read_text(encoding="utf-8"))["tasks"]
    if args.tasks:
        tasks = [task for task in tasks if task["id"] in args.tasks]
    work_root = Path(args.work_root)
    meter = provenance.Meter()
    rows = []
    for attempt in range(args.repeat):
        for task in tasks:
            workspace = work_root / f"repeat_{attempt}" / task["id"]
            if workspace.exists():
                shutil.rmtree(workspace)
            shutil.copytree(ROOT / task["fixture_repo"], workspace)
            agent, exit_info, seconds = run_one(task, workspace, args, api_key)
            calls = usage_of(agent, args.model)
            cost = 0.0
            for call in calls:
                meter.record(args.model, call, when=call["when"])
                call_cost = provenance.call_cost(args.model, call["input_tokens"], call["cached_tokens"], call["output_tokens"], call["when"])
                cost = None if cost is None or call_cost is None else cost + call_cost
            verifier = subprocess.run(task["verifier"], cwd=workspace, shell=True, capture_output=True, text=True, check=False)
            artifact_exists = (workspace / task["artifact_path"]).exists()
            submitted = exit_info.get("exit_status") == "Submitted"
            within_budget = agent.n_calls <= int(task["step_budget"])
            passed = verifier.returncode == 0 and artifact_exists and submitted and within_budget
            if passed:
                attribution = None
            elif exit_info.get("exit_status") == "LimitsExceeded":
                attribution = "step_limit"
            elif exit_info.get("exit_status") == "RepeatedFormatError":
                attribution = "format_error_loop"
            elif not submitted:
                attribution = "model_error"
            elif verifier.returncode != 0:
                attribution = "wrong_or_incomplete_edit"
            else:
                attribution = "other"
            rows.append(
                {
                    "id": task["id"],
                    "category": task["category"],
                    "repeat": attempt,
                    "passed": passed,
                    "failure_attribution": attribution,
                    "exit_status": exit_info.get("exit_status"),
                    "model_calls": agent.n_calls,
                    "seconds": round(seconds, 1),
                    "verifier_stderr": verifier.stderr[-500:],
                    "metrics": {
                        "input_tokens": sum(int(call["input_tokens"] or 0) for call in calls),
                        "cached_tokens": sum(int(call["cached_tokens"] or 0) for call in calls),
                        "output_tokens": sum(int(call["output_tokens"] or 0) for call in calls),
                        "cost_usd": None if cost is None else round(cost, 6),
                    },
                }
            )
            print(f"{task['id']} repeat={attempt} passed={passed} exit={exit_info.get('exit_status')} calls={agent.n_calls}", flush=True)

    passed = sum(row["passed"] for row in rows)
    costs = [row["metrics"]["cost_usd"] for row in rows]
    total_cost = round(sum(costs), 6) if costs and None not in costs else None
    attributions = {}
    for row in rows:
        if row["failure_attribution"]:
            attributions[row["failure_attribution"]] = attributions.get(row["failure_attribution"], 0) + 1
    summary = {
        "runs": len(rows),
        "passed": passed,
        "pass_at_1": round(passed / len(rows), 4) if rows else None,
        "cost_usd": total_cost,
        "cost_per_passed_run_usd": round(total_cost / passed, 6) if total_cost is not None and passed else None,
        "avg_model_calls": round(sum(row["model_calls"] for row in rows) / len(rows), 2) if rows else None,
        "failure_attributions": attributions,
    }
    benchmark_id, title = BENCHMARKS.get(benchmark_path.name, (benchmark_path.stem, benchmark_path.stem))
    runtime = {
        "provider": "deepseek",
        "model": args.model,
        "model_version": provenance.PRICES.get(args.model, {}).get("model_version", ""),
        "thinking": False,
        "baseline": {"agent": "mini-swe-agent", "version": mini_version(), "environment": f"docker {args.image}"},
    }
    result = provenance.build_result(
        benchmark=provenance.benchmark_info(benchmark_id, "能不能把活干完", title, "fixture", benchmark_path=benchmark_path),
        runtime=runtime,
        summary=summary,
        rows=rows,
        command="uv run --python 3.12 --project ~/code/mini-swe-agent --with fastapi --with orjson python scripts/run_mini_baseline.py " + " ".join(argv if argv is not None else sys.argv[1:]),
        repeat=args.repeat,
        meter=meter,
        headline={"metric": "pass@1", "value": summary["pass_at_1"], "detail": f"{passed}/{len(rows)} runs passed"},
    )
    # 信封里 agent 默认是 bale，这里换成对照组。
    result["runtime"]["agent"] = "mini-swe-agent"
    out = provenance.result_path(benchmark_id, "mini-swe-agent", result["runtime"])
    provenance.write_result(result, out, secrets=[api_key])
    print(json.dumps(summary, ensure_ascii=False))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
