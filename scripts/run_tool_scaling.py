#!/usr/bin/env python3
"""工具规模化实验。

只测 prompt 体积（不调模型、不花钱）：
    uv run python scripts/run_tool_scaling.py --context-only --tool-protocol native

在真实模型上测选择准确率：
    uv run python scripts/run_tool_scaling.py --provider deepseek --tool-protocol native --repeat 2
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
from bale.evaluation.tool_scaling import (  # noqa: E402
    DEFAULT_MODES,
    DEFAULT_SIZES,
    measure_tool_context,
    render_tool_scaling_markdown,
    run_tool_scaling,
)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--tool-protocol", choices=("text", "native"), default="native")
    parser.add_argument("--sizes", type=int, nargs="+", default=list(DEFAULT_SIZES))
    parser.add_argument("--modes", nargs="+", choices=DEFAULT_MODES, default=list(DEFAULT_MODES))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--context-only", action="store_true", help="Only measure prompt size; no model calls.")
    parser.add_argument("--out-dir", default=None, help="Defaults to benchmarks/results/<benchmark>/.")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    command = "uv run python scripts/run_tool_scaling.py " + " ".join(argv if argv is not None else sys.argv[1:])
    context = measure_tool_context(args.sizes, args.modes, args.tool_protocol)
    by_key = {(row["mode"], row["size"]): row for row in context["rows"]}
    largest = max(args.sizes)
    headline = None
    if ("all", largest) in by_key and ("deferred", largest) in by_key:
        full, lazy = by_key[("all", largest)]["total_chars"], by_key[("deferred", largest)]["total_chars"]
        headline = {"metric": "tool_context_chars_reduction", "value": round(1 - lazy / full, 4), "detail": f"{largest} external tools: {full} -> {lazy} chars"}
    code = provenance.code_state()
    outputs = []
    envelope = provenance.build_result(
        benchmark=provenance.benchmark_info("tool-context", "工具调用", "工具定义占多少上下文", "synthetic", task_count=len(context["rows"])),
        runtime={"provider": None, "model": None, "tool_protocol": args.tool_protocol},
        summary={"rows": context["rows"]},
        rows=context["rows"],
        command=command.replace("--context-only", "").strip() + " --context-only",
        repeat=1,
        headline=headline,
        extra={"deterministic": True},
    )
    outputs.append(provenance.write_result(envelope, _out(args, "tool-context", args.tool_protocol, code)))

    result = None
    if not args.context_only:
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
        result = run_tool_scaling(
            lambda task, size, mode: meter.wrap(_build_model_client(cli_args)),
            sizes=args.sizes,
            modes=args.modes,
            tool_protocol=args.tool_protocol,
            repeat=args.repeat,
        )
        rows = result["rows"]
        deferred = [row for row in rows if row["mode"] == "deferred"]
        loaded = [row for row in rows if row["mode"] == "all"]
        detail = []
        for name, items in (("deferred", deferred), ("all", loaded)):
            if items:
                detail.append(f"{name} {sum(row['correct'] for row in items)}/{len(items)}")
        envelope = provenance.build_result(
            benchmark=provenance.benchmark_info("tool-selection", "工具调用", "工具多了还选得对吗", "fixture", task_count=len({row["task"] for row in rows})),
            runtime={**provenance.model_runtime(probe, provider), "tool_protocol": args.tool_protocol},
            summary=result["summary"],
            rows=rows,
            command=command,
            repeat=args.repeat,
            meter=meter,
            headline={
                "metric": "deferred_selection_accuracy",
                "value": round(sum(row["correct"] for row in deferred) / len(deferred), 4) if deferred else None,
                "detail": ", ".join(detail),
            },
            extra={"config": {"sizes": args.sizes, "modes": args.modes}},
        )
        outputs.append(provenance.write_result(envelope, _out(args, "tool-selection", args.tool_protocol, envelope["runtime"])))
    print(render_tool_scaling_markdown(result=result, context=context))
    for path in outputs:
        print(f"wrote {path}")
    return 0


def _out(args, benchmark_id, variant, runtime):
    if args.out_dir:
        return Path(args.out_dir) / provenance.result_path(benchmark_id, variant, runtime).name
    return provenance.result_path(benchmark_id, variant, runtime)


if __name__ == "__main__":
    raise SystemExit(main())
