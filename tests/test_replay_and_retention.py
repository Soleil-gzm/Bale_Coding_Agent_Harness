import json

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.cli import main as cli_main
from bale.evaluation.retention import render_retention_markdown, run_context_retention, run_recall_experiment
from bale.evaluation.metrics import MEMORY_EXPERIMENT_TASKS
from bale.replay import replay, report_from_trace, show_step


def run_once(tmp_path, outputs, **kwargs):
    (tmp_path / "README.md").write_text("demo readme\n", encoding="utf-8")
    agent = Bale(
        model_client=FakeModelClient(outputs, native=kwargs.pop("native", False)),
        workspace=WorkspaceContext.build(tmp_path),
        session_store=SessionStore(tmp_path / ".bale" / "sessions"),
        approval_policy="auto",
        **kwargs,
    )
    agent.ask("what does the readme say?")
    return agent


def test_replay_of_a_clean_run_has_no_problems(tmp_path):
    agent = run_once(tmp_path, ["<tool>{bad json}</tool>", '<tool>{"name":"read_file","args":{"path":"README.md"}}</tool>', "<final>demo</final>"])
    run_id = agent.current_task_state.run_id

    result = replay(agent.run_store, run_id)

    assert result["ok"], result["problems"]
    assert result["model_steps"] == 3
    assert result["recomputed_report"]["tool_steps"] == 1
    assert result["recomputed_report"]["attempts"] == 3


def test_replay_works_for_native_runs(tmp_path):
    agent = run_once(
        tmp_path,
        [{"tool_calls": [{"name": "read_file", "args": {"path": "README.md"}}]}, "demo"],
        native=True,
        tool_protocol="native",
    )

    assert replay(agent.run_store, agent.current_task_state.run_id)["ok"]


def test_replay_detects_tampered_blob_and_report(tmp_path):
    agent = run_once(tmp_path, ["<final>demo</final>"])
    store = agent.run_store
    run_id = agent.current_task_state.run_id
    blob = next(store.run_dir(run_id).joinpath("blobs").iterdir())
    blob.write_text("tampered", encoding="utf-8")
    report = json.loads(store.report_path(run_id).read_text(encoding="utf-8"))
    report["tool_steps"] = 5
    store.report_path(run_id).write_text(json.dumps(report), encoding="utf-8")

    result = replay(store, run_id)

    assert not result["ok"]
    assert any("does not match its hash" in problem for problem in result["problems"]["blobs"])
    assert result["problems"]["report"] == ["report.tool_steps=5 but trace gives 0"]


def test_replay_flags_parser_drift(tmp_path, monkeypatch):
    agent = run_once(tmp_path, ['<tool>{"name":"read_file","args":{"path":"README.md"}}</tool>', "<final>demo</final>"])
    monkeypatch.setattr(Bale, "parse", staticmethod(lambda raw: ("final", raw)))

    result = replay(agent.run_store, agent.current_task_state.run_id)

    assert result["problems"]["parsing"] == ["step 1: recorded kind=tool but the current parser says final"]


def test_replay_cli_and_show_step(tmp_path, capsys):
    agent = run_once(tmp_path, ["<final>demo</final>"])
    run_id = agent.current_task_state.run_id

    assert cli_main(["replay", run_id, "--cwd", str(tmp_path)]) == 0
    assert "- report: ok" in capsys.readouterr().out
    text = show_step(agent.run_store, run_id, 1)
    assert "Current user request:" in text and "<final>demo</final>" in text
    assert cli_main(["replay", "run_missing", "--cwd", str(tmp_path)]) == 2


def test_report_from_trace_handles_stopped_runs():
    events = [{"event": "model_requested"}, {"event": "run_finished", "stop_reason": "step_limit_reached", "status": "stopped", "final_answer": "x"}]

    assert report_from_trace(events) == {"stop_reason": "step_limit_reached", "status": "stopped", "final_answer": "x", "tool_steps": 0, "attempts": 1}


def test_context_retention_reports_compression_and_fact_survival():
    result = run_context_retention(file_counts=(4, 16))
    by_count = {row["files"]: row for row in result["summary"]}

    assert by_count[16]["compression_ratio"] > by_count[4]["compression_ratio"] > 0
    assert by_count[4]["head_fact_retention"] == 1.0
    # 每条历史最多保留 900 字符、从尾部截，文件末尾的事实即使刚读过也留不下来。
    assert by_count[4]["tail_fact_retention"] == 0.0
    assert by_count[16]["head_fact_retention"] < 1.0
    assert "| 16 |" in render_retention_markdown(context=result)


def test_recall_experiment_shows_memory_keeps_facts_pushed_out_of_history():
    result = run_recall_experiment(gaps=(0, 12), tasks=MEMORY_EXPERIMENT_TASKS[:3])
    summary = {(row["variant"], row["gap"]): row for row in result["summary"]}

    assert summary[("memory_on", 0)]["fact_in_memory_rate"] == 1.0
    assert summary[("memory_off", 0)]["fact_in_transcript_rate"] == 1.0
    assert summary[("memory_off", 12)]["fact_in_prompt_rate"] == 0.0
    assert summary[("memory_on", 12)]["fact_in_prompt_rate"] == 1.0


def test_recall_experiment_with_model_counts_followup_reads():
    def factory(task):
        return FakeModelClient([f'<tool>{{"name":"read_file","args":{{"path":"{task["filename"]}"}}}}</tool>', f"<final>{task['fact']}</final>"])

    result = run_recall_experiment(gaps=(0,), model_client_factory=factory, tasks=MEMORY_EXPERIMENT_TASKS[:2])

    for row in result["summary"]:
        assert row["followup_reads"] == 2
        assert row["answer_has_fact_rate"] == 1.0
