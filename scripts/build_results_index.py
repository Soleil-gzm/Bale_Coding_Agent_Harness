#!/usr/bin/env python3
"""汇总 benchmarks/results/ 下的评测结果，写出 benchmarks/results/index.json。

个人站的评测页只读这个目录：index.json 列出每个评测测过哪些版本、主数字和花费，
详情再去读它指向的结果文件。

    uv run python scripts/build_results_index.py
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "results"

RULES = [
    "跑几次就写几次，不挑最好的一次。",
    "FAIL 就是 FAIL；provider 没返回的字段记 null（N/A），不算 0。",
    "task_source：fixture 是自造的小仓库任务，synthetic 是不调模型的合成会话，real 是真实仓库的任务。",
    "deterministic 为 true 的结果不调模型，任何机器上重跑都应该一样。",
    "花费按 DeepSeek 官方价目估算（见每份结果的 cost.price_source），按调用时刻区分高峰价。",
    "dirty 为 true 表示跑的时候有未提交的改动，结果对不上 commit。",
]

# 旧格式的结果目录：不进主数字，只作为作者实验参考列出来。
LEGACY = {
    "main-resume-repro-2026-06-07": "作者实验参考：2026-06-07 在旧 main 上用脚本模型跑的，简历 2.0 的数字出自这里，证明的是 harness 合同，不是真实模型表现。",
}


def entry(path, result):
    runtime = result.get("runtime") or {}
    reproducibility = result.get("reproducibility") or {}
    cost = result.get("cost") or {}
    return {
        "file": str(path.relative_to(RESULTS)),
        "variant": path.stem.split("-", 2)[-1],
        "bale_version": runtime.get("bale_version"),
        "commit": runtime.get("commit"),
        "dirty": runtime.get("dirty"),
        "agent": runtime.get("agent"),
        "model": runtime.get("model"),
        "model_version": runtime.get("model_version"),
        "response_models": runtime.get("response_models"),
        "thinking": runtime.get("thinking"),
        "tool_protocol": runtime.get("tool_protocol"),
        "date": reproducibility.get("date"),
        "repeat": reproducibility.get("repeat"),
        "command": reproducibility.get("command"),
        "headline": result.get("headline"),
        "cost_usd": cost.get("cost_usd"),
        "model_calls": cost.get("model_calls"),
    }


def build_index():
    benchmarks = {}
    for path in sorted(RESULTS.glob("*/*.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        if result.get("schema_version", 0) < 3 or "benchmark" not in result:
            continue
        info = result["benchmark"]
        item = benchmarks.setdefault(
            info["id"],
            {
                "id": info["id"],
                "group": info.get("group"),
                "title": info.get("title"),
                "task_source": info.get("task_source"),
                "task_set": info.get("task_set"),
                "task_set_sha256": info.get("task_set_sha256"),
                "task_count": info.get("task_count"),
                "deterministic": bool(result.get("deterministic")),
                "results": [],
            },
        )
        item["results"].append(entry(path, result))
    for item in benchmarks.values():
        item["results"].sort(key=lambda row: (row["date"] or "", row["file"]))
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rules": RULES,
        "benchmarks": sorted(benchmarks.values(), key=lambda item: (item["group"] or "", item["id"])),
        "legacy": [{"dir": name, "note": note} for name, note in LEGACY.items() if (RESULTS / name).is_dir()],
    }


def main(argv=None):
    index = build_index()
    out = RESULTS / "index.json"
    out.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(index['benchmarks'])} benchmarks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
