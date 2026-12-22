#!/usr/bin/env python3
"""在真实模型上跑 benchmarks/real_tasks.json。

例子：
    uv run python scripts/run_real_eval.py --provider deepseek --repeat 3 --label text
    uv run python scripts/run_real_eval.py --compare benchmarks/results/real-eval/a.json benchmarks/results/real-eval/b.json

provider、model、base url 和 API key 的读取方式与 bale CLI 完全一样（.env 或环境变量）。
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bale.cli import (  # noqa: E402
    _build_model_client,
    _effective_provider,
    build_arg_parser,
    missing_api_key_message,
)
from bale.config import load_project_env  # noqa: E402
from bale.evaluation import provenance  # noqa: E402
from bale.evaluation.real_eval import (  # noqa: E402
    DEFAULT_REAL_BENCHMARK_PATH,
    render_real_eval_markdown,
    run_real_eval,
)

# 任务集文件名 -> 评测页上的 id 和标题。
BENCHMARKS = {
    "real_tasks.json": ("coding-tasks", "10 道小修改任务"),
    "hard_tasks.json": ("coding-tasks-hard", "8 道多文件任务"),
}


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", default=None, help="Same as bale --provider.")
    parser.add_argument("--model", default=None, help="Same as bale --model.")
    parser.add_argument("--base-url", default=None, help="Same as bale --base-url.")
    parser.add_argument("--benchmark", default=str(DEFAULT_REAL_BENCHMARK_PATH))
    parser.add_argument("--repeat", type=int, default=1, help="Runs per task; pass@1 is averaged over them.")
    parser.add_argument("--tasks", nargs="*", default=None, help="Only run these task ids.")
    parser.add_argument("--max-new-tokens", type=int, default=1024)
    parser.add_argument("--tool-protocol", choices=("text", "native"), default="text")
    parser.add_argument(
        "--extra-tools",
        nargs="*",
        default=[],
        help="Add these tools to every task's allowed_tools, e.g. --extra-tools delegate for an on/off comparison.",
    )
    parser.add_argument("--label", default="", help="Name for this configuration in the comparison table.")
    parser.add_argument("--out", default=None, help="Result JSON path. Defaults to benchmarks/results/<benchmark>/<version>-<commit>-<label>.json")
    parser.add_argument("--compare", nargs="+", default=None, help="Render a comparison table from saved result files and exit.")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.compare:
        results = [json.loads(Path(path).read_text(encoding="utf-8")) for path in args.compare]
        print(render_real_eval_markdown(results))
        return 0

    load_project_env(ROOT)
    cli_argv = []
    for flag, value in (("--provider", args.provider), ("--model", args.model), ("--base-url", args.base_url)):
        if value:
            cli_argv += [flag, value]
    cli_args = build_arg_parser().parse_args(cli_argv)
    provider = _effective_provider(cli_args)
    probe = _build_model_client(cli_args)
    if missing_api_key_message(probe, provider):
        print(f"error: {missing_api_key_message(probe, provider)}", file=sys.stderr)
        return 2
    meter = provenance.Meter()

    def factory(task, workspace):
        return meter.wrap(_build_model_client(cli_args))

    runtime = {**provenance.model_runtime(probe, provider), "tool_protocol": args.tool_protocol}
    # 默认标签带上额外工具，开 / 关两轮的结果文件才不会同名互相覆盖。
    label = args.label or "+".join([args.tool_protocol, *args.extra_tools])
    benchmark_id, title = BENCHMARKS.get(Path(args.benchmark).name, (Path(args.benchmark).stem, Path(args.benchmark).stem))
    result = run_real_eval(
        factory,
        benchmark_path=args.benchmark,
        repeat=args.repeat,
        label=label,
        max_new_tokens=args.max_new_tokens,
        task_ids=set(args.tasks) if args.tasks else None,
        agent_kwargs={"tool_protocol": args.tool_protocol},
        model=runtime["model"],
        extra_tools=args.extra_tools,
    )
    summary = result["summary"]
    envelope = provenance.build_result(
        benchmark=provenance.benchmark_info(benchmark_id, "能不能把活干完", title, "fixture", benchmark_path=args.benchmark),
        runtime=runtime,
        summary=summary,
        rows=result["rows"],
        command="uv run python scripts/run_real_eval.py " + " ".join(argv if argv is not None else sys.argv[1:]),
        repeat=args.repeat,
        meter=meter,
        headline={"metric": "pass@1", "value": summary["pass_at_1"], "detail": f"{summary['passed']}/{summary['runs']} runs passed"},
        extra={"config": {"label": label, "max_new_tokens": args.max_new_tokens, "tasks": args.tasks, "extra_tools": args.extra_tools}},
    )
    out = Path(args.out) if args.out else provenance.result_path(benchmark_id, label, envelope["runtime"])
    provenance.write_result(envelope, out)
    print(render_real_eval_markdown([{**result, "label": label}]))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
