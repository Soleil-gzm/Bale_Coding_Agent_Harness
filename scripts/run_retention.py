#!/usr/bin/env python3
"""上下文事实保留率和记忆召回。

不调模型（确定性结果）：
    uv run python scripts/run_retention.py

follow-up 用真实模型回答，统计它还会不会重读文件：
    uv run python scripts/run_retention.py --provider deepseek
"""
import argparse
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
from bale.evaluation.retention import (  # noqa: E402
    render_retention_markdown,
    run_context_retention,
    run_recall_experiment,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", default=None, help="Run follow-up questions on this real provider.")
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--gaps", type=int, nargs="+", default=[0, 6, 12])
    args = parser.parse_args(argv)
    command = "uv run python scripts/run_retention.py " + " ".join(argv if argv is not None else sys.argv[1:])

    factory = None
    meter = provenance.Meter()
    runtime = {"provider": None, "model": None}
    if args.provider:
        load_project_env(ROOT)
        cli_argv = ["--provider", args.provider]
        for flag, value in (("--model", args.model), ("--base-url", args.base_url)):
            if value:
                cli_argv += [flag, value]
        cli_args = build_arg_parser().parse_args(cli_argv)
        provider = _effective_provider(cli_args)
        probe = _build_model_client(cli_args)
        if missing_api_key_message(probe, provider):
            print(f"error: {missing_api_key_message(probe, provider)}", file=sys.stderr)
            return 2
        runtime = provenance.model_runtime(probe, provider)

        def factory(task):
            return meter.wrap(_build_model_client(cli_args))

    code = provenance.code_state()
    context = run_context_retention()
    largest = context["summary"][-1]
    written = [
        provenance.write_result(
            provenance.build_result(
                benchmark=provenance.benchmark_info("context-retention", "设计有没有用", "压缩以后关键事实还在吗", "synthetic", task_count=len(context["summary"])),
                runtime={"provider": None, "model": None},
                summary=context["summary"],
                rows=context["rows"],
                command="uv run python scripts/run_retention.py",
                repeat=1,
                headline={
                    "metric": "head_fact_retention",
                    "value": largest["head_fact_retention"],
                    "detail": f"{largest['files']} files, {largest['compression_ratio']:.0%} compressed; tail facts {largest['tail_fact_retention']:.0%}",
                },
                extra={"deterministic": True},
            ),
            provenance.result_path("context-retention", "deterministic", code),
        )
    ]

    recall = run_recall_experiment(gaps=tuple(args.gaps), model_client_factory=factory)
    headline = None
    if factory is not None:
        # 只看读取已经被挤出最近窗口的情况（gap > 0）。
        reads = {variant: sum(entry["followup_reads"] for entry in recall["summary"] if entry["variant"] == variant and entry["gap"] > 0) for variant in ("memory_off", "memory_on")}
        runs = sum(entry["runs"] for entry in recall["summary"] if entry["variant"] == "memory_on" and entry["gap"] > 0)
        headline = {"metric": "followup_rereads", "value": reads["memory_on"], "baseline": reads["memory_off"], "detail": f"memory off {reads['memory_off']} vs on {reads['memory_on']} rereads over {runs} follow-ups"}
    written.append(
        provenance.write_result(
            provenance.build_result(
                benchmark=provenance.benchmark_info("memory-recall", "设计有没有用", "记忆能不能省掉重读", "fixture", task_count=len({row["task"] for row in recall["rows"]})),
                runtime=runtime,
                summary=recall["summary"],
                rows=recall["rows"],
                command=command,
                repeat=1,
                meter=meter if factory is not None else None,
                headline=headline,
                extra={"deterministic": factory is None, "config": {"gaps": args.gaps}},
            ),
            provenance.result_path("memory-recall", runtime.get("model") or "scripted", {**code, **runtime}),
        )
    )
    print(render_retention_markdown(context, recall))
    for path in written:
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
