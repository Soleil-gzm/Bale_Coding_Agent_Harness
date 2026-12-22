import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bale import FakeModelClient
from bale.evaluation import provenance
from bale.evaluation.real_eval import trace_metrics

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_peak_hours_follow_the_deepseek_schedule():
    # 2026-11-23 是周一。北京时间 10 点 = UTC 2 点，高峰；北京时间 13 点 = UTC 5 点，不是。
    assert provenance.is_peak(datetime(2026, 11, 23, 2, tzinfo=timezone.utc))
    assert not provenance.is_peak(datetime(2026, 11, 23, 5, tzinfo=timezone.utc))
    assert provenance.is_peak(datetime(2026, 11, 23, 9, 59, tzinfo=timezone.utc))
    assert not provenance.is_peak(datetime(2026, 11, 21, 2, tzinfo=timezone.utc))  # 周六


def test_call_cost_splits_cached_input_and_doubles_at_peak():
    off_peak = datetime(2026, 11, 21, 2, tzinfo=timezone.utc)
    cost = provenance.call_cost("deepseek-flash", 1_000_000, 400_000, 100_000, off_peak)
    assert cost == pytest.approx(0.4 * 0.003 + 0.6 * 0.15 + 0.1 * 0.6)
    peak = datetime(2026, 11, 23, 2, tzinfo=timezone.utc)
    assert provenance.call_cost("deepseek-flash", 1_000_000, 400_000, 100_000, peak) == pytest.approx(2 * cost)
    assert provenance.call_cost("some-other-model", 10, 0, 10) is None


def test_meter_records_usage_through_the_wrapper():
    meter = provenance.Meter()
    inner = FakeModelClient(["<final>ok</final>"])
    inner.model = "deepseek-flash"
    client = meter.wrap(inner)
    client.complete("hi", 10)
    meter.record("deepseek-flash", {"input_tokens": 1000, "cached_tokens": 500, "output_tokens": 100, "response_model": "deepseek-flash"})
    data = meter.to_dict()
    # FakeModelClient 不报 usage：那次调用算进调用数，不算进 token 和花费。
    assert data["model_calls"] == 2
    assert data["calls_without_usage"] == 1
    assert data["input_tokens"] == 1000
    assert data["cached_tokens"] == 500
    assert data["cost_usd"] is not None and data["cost_usd"] > 0
    assert data["response_models"] == ["deepseek-flash"]


def test_meter_cost_is_none_for_unpriced_models():
    meter = provenance.Meter()
    meter.record("unknown-model", {"input_tokens": 10, "output_tokens": 1})
    assert meter.to_dict()["cost_usd"] is None


def test_trace_metrics_adds_cost_per_call():
    events = [
        {"event": "model_parsed", "created_at": "2026-11-21T02:00:00+00:00", "completion_metadata": {"input_tokens": 2000, "cached_tokens": 1000, "output_tokens": 100}},
        {"event": "model_parsed", "created_at": "2026-11-21T02:01:00+00:00", "completion_metadata": {"input_tokens": 2000, "cached_tokens": 2000, "output_tokens": 100}},
    ]
    metrics = trace_metrics(events, model="deepseek-flash")
    expected = sum(provenance.call_cost("deepseek-flash", 2000, cached, 100) for cached in (1000, 2000))
    assert metrics["cost_usd"] == pytest.approx(expected)
    assert trace_metrics(events)["cost_usd"] is None


def test_write_result_scrubs_home_and_refuses_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_API_KEY", "sk-0123456789abcdef0123")
    result = {"rows": [{"run_dir": str(Path.home() / "work" / "x")}]}
    path = provenance.write_result(result, tmp_path / "r.json")
    assert str(Path.home()) not in path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="DEMO_API_KEY"):
        provenance.write_result({"leak": "sk-0123456789abcdef0123"}, tmp_path / "leak.json")
    with pytest.raises(ValueError):
        provenance.write_result({"leak": "another-secret-value-123"}, tmp_path / "leak2.json", secrets=["another-secret-value-123"])
    assert not (tmp_path / "leak.json").exists()


def test_result_envelope_has_provenance_fields():
    meter = provenance.Meter()
    result = provenance.build_result(
        benchmark=provenance.benchmark_info("coding-tasks", "能不能把活干完", "t", "fixture", benchmark_path=REPO_ROOT / "benchmarks" / "real_tasks.json"),
        runtime={"provider": "deepseek", "model": "deepseek-flash"},
        summary={},
        rows=[],
        command="cmd",
        repeat=3,
        meter=meter,
    )
    assert result["schema_version"] == provenance.RESULT_SCHEMA_VERSION
    assert result["benchmark"]["task_count"] == 10
    assert len(result["benchmark"]["task_set_sha256"]) == 64
    assert result["runtime"]["bale_version"]
    assert set(result["reproducibility"]) == {"command", "date", "repeat", "machine"}
    assert "node" not in result["reproducibility"]["machine"]


def test_task_set_hash_changes_when_a_fixture_changes(tmp_path, monkeypatch):
    fixture = tmp_path / "fx"
    fixture.mkdir()
    (fixture / "a.py").write_text("x = 1\n", encoding="utf-8")
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps({"tasks": [{"id": "t", "fixture_repo": str(fixture)}]}), encoding="utf-8")
    monkeypatch.setattr(provenance, "REPO_ROOT", tmp_path)
    before = provenance.task_set_sha256(tasks)
    (fixture / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert provenance.task_set_sha256(tasks) != before


def test_results_index_lists_versions_and_skips_old_formats(tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import build_results_index

    results = tmp_path / "results"
    (results / "coding-tasks").mkdir(parents=True)
    (results / "old").mkdir()
    (results / "old" / "x.json").write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
    envelope = {
        "schema_version": 3,
        "benchmark": {"id": "coding-tasks", "group": "g", "title": "t", "task_source": "fixture"},
        "runtime": {"bale_version": "0.2.0", "commit": "abc", "model": "deepseek-flash"},
        "reproducibility": {"date": "2026-11-21T00:00:00+00:00", "repeat": 3},
        "cost": {"cost_usd": 0.01},
        "headline": {"metric": "pass@1", "value": 0.9},
    }
    (results / "coding-tasks" / "0.2.0-abc1234-native.json").write_text(json.dumps(envelope), encoding="utf-8")
    monkeypatch.setattr(build_results_index, "RESULTS", results)
    index = build_results_index.build_index()
    assert [item["id"] for item in index["benchmarks"]] == ["coding-tasks"]
    row = index["benchmarks"][0]["results"][0]
    assert row["variant"] == "native"
    assert row["headline"]["value"] == 0.9
    assert row["cost_usd"] == 0.01


def test_write_result_scrubs_truncated_temp_paths_from_model_text(tmp_path):
    result = {"final_answer": "run it from /private/var/folders/1c/lpj4h9q1 and /Users/someone/x"}
    text = provenance.write_result(result, tmp_path / "r.json").read_text(encoding="utf-8")
    assert "/var/folders" not in text and "someone" not in text


def test_recovery_and_writes_script_writes_two_deterministic_results(tmp_path, monkeypatch):
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import run_recovery_and_writes

    monkeypatch.setattr(provenance, "REPO_ROOT", tmp_path)
    assert run_recovery_and_writes.main(["--repeat", "1", "--steps", "3"]) == 0
    files = sorted(tmp_path.glob("benchmarks/results/*/*.json"))
    assert [path.parent.name for path in files] == ["recovery", "session-writes"]
    for path in files:
        result = json.loads(path.read_text(encoding="utf-8"))
        assert result["deterministic"] is True
        assert result["headline"]["value"] is not None
