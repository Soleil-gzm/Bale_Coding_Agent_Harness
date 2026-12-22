#!/usr/bin/env python3
"""恢复和会话写入量。两项都不调真实模型，结果是确定性的：

    uv run python scripts/run_recovery_and_writes.py

恢复：10 个场景（正常 checkpoint、文件被改过、换了工作区、session 格式不对等），
开 / 关恢复各跑 3 次。用的是脚本模型：prompt 里带齐了恢复状态它才答「恢复成功」，
所以这里测的是 Bale 有没有把该恢复的状态放回 prompt、有没有认出不该信的 checkpoint，
不是真实模型会不会接着干活。

会话写入量：假模型连续读 N 个文件，统计 session 文件一共写了多少字节。
"""
import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from measure_session_writes import measure  # noqa: E402

from bale.evaluation import provenance  # noqa: E402
from bale.evaluation.metrics import RECOVERY_ABLATION_TASKS, run_recovery_ablation_v2  # noqa: E402

SCRIPTED = {"provider": None, "model": "scripted"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--steps", type=int, nargs="+", default=[10, 25, 50])
    args = parser.parse_args(argv)
    command = "uv run python scripts/run_recovery_and_writes.py " + " ".join(argv if argv is not None else sys.argv[1:])
    code = provenance.code_state()
    written = []

    with tempfile.TemporaryDirectory() as tmp:
        recovery = run_recovery_ablation_v2(artifact_path=Path(tmp) / "recovery.json", repetitions=args.repeat)
    summary = {variant: data["summary"] for variant, data in recovery["variants"].items()}
    rows = [row for data in recovery["variants"].values() for row in data["rows"]]
    on, off = summary["resume_enabled"], summary["resume_disabled"]
    written.append(
        provenance.write_result(
            provenance.build_result(
                benchmark=provenance.benchmark_info("recovery", "设计有没有用", "中断以后能不能接着干", "synthetic", task_count=len(RECOVERY_ABLATION_TASKS)),
                runtime=SCRIPTED,
                summary=summary,
                rows=rows,
                command=command,
                repeat=args.repeat,
                headline={
                    "metric": "resume_success_rate",
                    "value": on["resume_success_rate"],
                    "baseline": off["resume_success_rate"],
                    "detail": (
                        f"resume on {on['resume_success_rate']:.0%} vs off {off['resume_success_rate']:.0%}; "
                        f"workspace drift detected {on['workspace_drift_detection_rate']:.0%}, "
                        f"false accept {on['resume_false_accept_rate']:.0%} (scripted model)"
                    ),
                },
                extra={"deterministic": True},
            ),
            provenance.result_path("recovery", "scripted", code),
        )
    )

    writes = {steps: measure(steps) for steps in args.steps}
    longest = max(writes)
    written.append(
        provenance.write_result(
            provenance.build_result(
                benchmark=provenance.benchmark_info("session-writes", "设计有没有用", "长会话写了多少盘", "synthetic", task_count=len(writes)),
                runtime=SCRIPTED,
                summary=[{"steps": steps, **stats} for steps, stats in writes.items()],
                rows=[],
                command=command,
                repeat=1,
                headline={
                    "metric": "session_bytes_written",
                    "value": writes[longest]["bytes"],
                    "detail": f"{longest} steps: {writes[longest]['bytes'] / 1e6:.2f} MB over {writes[longest]['saves']} saves, {writes[longest]['checkpoints_kept']} checkpoints kept",
                },
                extra={"deterministic": True},
            ),
            provenance.result_path("session-writes", "deterministic", code),
        )
    )
    for path in written:
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
