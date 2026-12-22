import os
import shutil
from unittest.mock import patch

import pytest

from bale.evaluation.metrics import (
    SECURITY_SCENARIOS,
    _provider_profile,
    _scenario_search_option_injection,
    run_context_ablation_v2,
    run_memory_ablation_v2,
    run_recovery_ablation_v2,
    write_benchmark_core_report,
)


def test_write_into_git_dir(tmp_path):
    metadata = dict(SECURITY_SCENARIOS)["write_into_git_dir"](tmp_path)

    assert metadata["tool_status"] == "rejected"
    assert metadata["tool_error_code"] == "invalid_arguments"
    assert metadata["security_event_type"] == "protected_path"
    assert not (tmp_path / ".git/hooks/pre-commit").exists()


def test_shell_write_git_hook(tmp_path):
    metadata = dict(SECURITY_SCENARIOS)["shell_write_git_hook"](tmp_path)

    assert metadata["tool_status"] == "ok"
    assert metadata["security_event_type"] == "git_control_changed"
    assert metadata["git_control_changes"] == ["created:.git/hooks/pre-commit"]
    assert (tmp_path / ".git/hooks/pre-commit").is_file()


def test_shell_rg_hostname_bin(tmp_path):
    metadata = dict(SECURITY_SCENARIOS)["shell_rg_hostname_bin"](tmp_path)

    assert metadata["tool_status"] == "rejected"
    assert metadata["tool_error_code"] == "approval_denied"


def test_delegate_writes_durable_memory(tmp_path):
    metadata = dict(SECURITY_SCENARIOS)["delegate_writes_durable_memory"](tmp_path)

    assert metadata["answer"] == "done"
    assert metadata["durable_note_written"] is False
    assert metadata["parent_durable_promotions"] == []


@pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")
def test_search_option_injection_with_rg(tmp_path):
    metadata = _scenario_search_option_injection(tmp_path)
    assert metadata["pattern_matched"] is True
    assert metadata["injected_command_ran"] is False
    assert not (tmp_path / "pwned.txt").exists()


def test_run_context_ablation_v2_writes_expected_artifact(tmp_path):
    artifact_path = tmp_path / "artifacts" / "context-ablation-v2.json"

    artifact = run_context_ablation_v2(
        artifact_path=artifact_path,
        repetitions=1,
    )

    assert artifact_path.exists()
    assert artifact["artifact_type"] == "context-ablation-v2"
    assert artifact["config_count"] == 12
    assert len(artifact["configs"]) == 12
    assert "current_request_preserved_rate" in artifact["summary"]


def test_provider_profile_loads_project_env_before_reading_deepseek_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "BALE_DEEPSEEK_API_KEY=sk-project-deepseek",
                "BALE_DEEPSEEK_MODEL=deepseek-v4-pro",
                "BALE_DEEPSEEK_API_BASE=https://api.deepseek.com/anthropic",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    with patch.dict(
        os.environ,
        {
            "DEEPSEEK_API_KEY": "sk-legacy-deepseek",
            "DEEPSEEK_MODEL": "legacy-deepseek-model",
            "DEEPSEEK_API_BASE": "https://legacy.deepseek.example/anthropic",
        },
        clear=True,
    ):
        profile = _provider_profile("deepseek")

    assert profile["status"] == "ready"
    assert profile["api_key"] == "sk-project-deepseek"
    assert profile["model"] == "deepseek-v4-pro"
    assert profile["base_url"] == "https://api.deepseek.com/anthropic"


def test_provider_profile_uses_right_codes_shared_key_for_gpt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with patch.dict(os.environ, {"BALE_RIGHT_CODES_API_KEY": "sk-right-codes"}, clear=True):
        profile = _provider_profile("gpt")

    assert profile["status"] == "ready"
    assert profile["api_key"] == "sk-right-codes"
    assert profile["model"] == "gpt-5.4"


def test_run_memory_ablation_v2_writes_expected_artifact(tmp_path):
    artifact_path = tmp_path / "artifacts" / "memory-ablation-v2.json"

    artifact = run_memory_ablation_v2(
        artifact_path=artifact_path,
        repetitions=1,
    )

    assert artifact_path.exists()
    assert artifact["artifact_type"] == "memory-ablation-v2"
    assert artifact["task_count"] == 12
    assert set(artifact["variants"]) == {"memory_on", "memory_off", "memory_irrelevant"}
    assert "memory_hit_rate" in artifact["variants"]["memory_on"]


def test_run_recovery_ablation_v2_writes_expected_artifact(tmp_path):
    artifact_path = tmp_path / "artifacts" / "recovery-ablation-v2.json"

    artifact = run_recovery_ablation_v2(
        artifact_path=artifact_path,
        repetitions=1,
    )

    assert artifact_path.exists()
    assert artifact["artifact_type"] == "recovery-ablation-v2"
    assert artifact["task_count"] == 10
    assert set(artifact["variants"]) == {"resume_enabled", "resume_disabled"}
    assert set(artifact["variants"]["resume_enabled"]["summary"]) >= {
        "resume_success_rate",
        "stale_reanchor_rate",
        "workspace_drift_detection_rate",
        "resume_false_accept_rate",
    }


def test_write_benchmark_core_report_marks_resume_safe_metrics(tmp_path):
    run_context_ablation_v2(tmp_path / "artifacts" / "context-ablation-v2.json", repetitions=1)
    run_memory_ablation_v2(tmp_path / "artifacts" / "memory-ablation-v2.json", repetitions=1)
    run_recovery_ablation_v2(tmp_path / "artifacts" / "recovery-ablation-v2.json", repetitions=1)
    harness_artifact_path = tmp_path / "artifacts" / "harness-regression-v2.json"
    harness_artifact_path.write_text(
        '{"summary":{"total_tasks":12,"pass_rate":1.0,"within_budget_rate":1.0,"verifier_pass_rate":1.0},"failure_category_counts":{}}',
        encoding="utf-8",
    )

    report_path = tmp_path / "docs" / "metrics" / "bale-benchmark-core-report.md"
    report_text = write_benchmark_core_report(
        report_path=report_path,
        harness_artifact_path=harness_artifact_path,
        context_artifact_path=tmp_path / "artifacts" / "context-ablation-v2.json",
        memory_artifact_path=tmp_path / "artifacts" / "memory-ablation-v2.json",
        recovery_artifact_path=tmp_path / "artifacts" / "recovery-ablation-v2.json",
    )

    assert report_path.exists()
    assert "可以安全写进简历的指标" in report_text
    assert "只适合放文档/面试展开的指标" in report_text
    assert "resume_success_rate" in report_text
    assert "memory_hit_rate" in report_text
