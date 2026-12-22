import json
import subprocess

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.agent_loop import AgentLoop
from bale.replay import replay


def build_agent(tmp_path, outputs, *, approval_policy="auto", **kwargs):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path)
    store = SessionStore(tmp_path / ".bale" / "sessions")
    return Bale(
        model_client=FakeModelClient(outputs),
        workspace=workspace,
        session_store=store,
        approval_policy=approval_policy,
        **kwargs,
    )


@pytest.fixture
def tracked_file(tmp_path):
    path = tmp_path / "hello.txt"
    path.write_text("alpha", encoding="utf-8")
    (tmp_path / ".gitignore").write_text(".bale/\n", encoding="utf-8")
    for args in (
        ["init"],
        ["config", "user.name", "Bale Test"],
        ["config", "user.email", "bale@example.com"],
        ["add", ".gitignore", path.name],
        ["commit", "-m", "Initial files"],
    ):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    return path


def run_trace(agent):
    path = agent.run_store.trace_path(agent.current_task_state)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("fail_after_patch", [False, True])
def test_own_patch_refreshes_prefix_without_workspace_mismatch(tmp_path, tracked_file, fail_after_patch):
    agent = build_agent(tmp_path, [
        '<tool name="patch_file" path="hello.txt"><old_text>alpha</old_text><new_text>beta</new_text></tool>',
        "<final>Done.</final>",
    ])
    if fail_after_patch:
        patch = agent.tools["patch_file"]["run"]

        def patch_then_fail(args):
            patch(args)
            raise RuntimeError("failed after writing")

        agent.tools["patch_file"] = {**agent.tools["patch_file"], "run": patch_then_fail}

    assert agent.ask("Patch hello.txt") == "Done."
    assert tracked_file.read_text(encoding="utf-8") == "beta"
    events = run_trace(agent)
    first, following = [event["prompt_metadata"] for event in events if event["event"] == "prompt_built"]
    tool, = [event for event in events if event["event"] == "tool_executed"]
    assert tool["tool_status"] == ("partial_success" if fail_after_patch else "ok")
    assert tool["workspace_fingerprint"] == following["workspace_fingerprint"] != first["workspace_fingerprint"]
    assert following["workspace_changed"] is True
    assert following["prefix_changed"] is True
    assert all(event["event"] != "runtime_identity_mismatch" for event in events)
    assert not any(event["event"] == "checkpoint_created" and event["trigger"] == "workspace_mismatch" for event in events)


@pytest.mark.parametrize("second_tool", [
    '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":1}}</tool>',
    '<tool>{"name":"run_shell","args":{"command":"echo hi"}}</tool>',
], ids=["read_file", "run_shell"])
def test_external_edit_triggers_workspace_mismatch_on_following_turn(tmp_path, tracked_file, second_tool):
    class ExternalEditClient(FakeModelClient):
        def complete(self, *args, **kwargs):
            if len(self.prompts) == 1:
                tracked_file.write_text("external edit", encoding="utf-8")
            return super().complete(*args, **kwargs)

    agent = build_agent(tmp_path, [])
    agent.model_client = ExternalEditClient([
        '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
        second_tool,
        "<final>Done.</final>",
    ])

    assert agent.ask("Inspect the project") == "Done."
    events = run_trace(agent)
    following_prompt = [i for i, event in enumerate(events) if event["event"] == "prompt_built"][2]
    _, tool = [event for event in events if event["event"] == "tool_executed"]
    assert tool["tool_status"] == "ok"
    if not tool["read_only"]:
        assert tool["workspace_fingerprint"] == events[following_prompt]["prompt_metadata"]["workspace_fingerprint"]
    assert any(
        event["event"] == "runtime_identity_mismatch" and "workspace_fingerprint" in event["fields"]
        for event in events[following_prompt + 1:]
    )


def test_agent_loop_runs_same_control_flow_as_bale_ask(tmp_path):
    (tmp_path / "hello.txt").write_text("alpha\n", encoding="utf-8")
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"read_file","args":{"path":"hello.txt","start":1,"end":1}}</tool>',
            "<final>Done.</final>",
        ],
    )

    answer = AgentLoop(agent).run("Inspect hello.txt")

    assert answer == "Done."
    assert agent.current_task_state.status == "completed"
    assert agent.run_store.report_path(agent.current_task_state.run_id).exists()


def test_bale_ask_delegates_to_agent_loop(tmp_path):
    agent = build_agent(tmp_path, ["<final>Facade works.</final>"])

    assert agent.ask("Use facade") == "Facade works."


@pytest.mark.parametrize("sequence, blocked", [
    ("AAA", True),
    ("ABAB", False),
    ("ABABA", True),
    ("ACACA", True),
    ("AWAWA", False),
    ("AA.", True),
    (".AA", True),
])
def test_repeated_calls_since_workspace_change(tmp_path, sequence, blocked):
    (tmp_path / "app.py").write_text("first\nsecond\n", encoding="utf-8")
    outputs = []
    for index, step in enumerate(sequence):
        name = "read_file"
        args = {"path": "app.py", "start": 1, "end": 1}
        if step == "B":
            args["end"] = 2
        elif step == "C":
            args["path"] = "README.md"
        elif step == ".":
            args["path"] = "./app.py"
        elif step == "W":
            name = "write_file"
            args = {"path": "app.py", "content": f"edit {index}\n"}
        outputs.append(f'<tool>{json.dumps({"name": name, "args": args})}</tool>')
    agent = build_agent(tmp_path, [*outputs, "<final>Done.</final>"])

    assert agent.ask("Inspect app.py") == "Done."
    events = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    expected = [""] * len(sequence)
    if blocked:
        expected[-1] = "repeated_identical_call"
    assert [event["tool_error_code"] for event in events] == expected


@pytest.mark.parametrize("commands, expected_errors", [
    (["git status", "git add -A", "git status", "git commit -qm x", "git status"], [""] * 5),
    (["git status", "git stash -u -q", "git status", "git stash pop -q", "git status"], [""] * 5),
    (["ls", "echo hi", "ls", "echo hi", "ls"], [""] * 5),
    (["echo hi"] * 3, ["", "", "repeated_identical_call"]),
], ids=["git-index", "git-stash", "interleaved-shell", "identical-write-shell"])
def test_repeated_shell_calls_after_side_effects(tmp_path, tracked_file, commands, expected_errors):
    outputs = [
        f'<tool>{json.dumps({"name": "run_shell", "args": {"command": command}})}</tool>'
        for command in commands
    ]
    agent = build_agent(tmp_path, [*outputs, "<final>Done.</final>"])

    assert agent.ask("Run the commands") == "Done."
    events = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    assert [event["tool_error_code"] for event in events] == expected_errors


def test_denied_write_does_not_reset_repeated_calls(tmp_path):
    read = '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":1}}</tool>'
    write = '<tool>{"name":"run_shell","args":{"command":"echo x > y"}}</tool>'
    agent = build_agent(tmp_path, [read, write, read, read, "<final>Done.</final>"], approval_policy="never")

    assert agent.ask("Inspect the README") == "Done."
    events = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    assert [event["tool_error_code"] for event in events] == ["", "approval_denied", "", "repeated_identical_call"]


def test_repeated_call_count_restarts_with_each_user_request(tmp_path):
    read = '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":1}}</tool>'
    agent = build_agent(tmp_path, [read, read, "<final>One.</final>", read, "<final>Two.</final>"])

    assert agent.ask("Read the README twice") == "One."
    assert agent.ask("Read it again") == "Two."
    events = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    assert [event["tool_error_code"] for event in events] == [""]


def test_unknown_tool_call_counts_toward_tool_steps(tmp_path):
    agent = build_agent(tmp_path, [
        '<tool>{"name":"nonexistent_tool","args":{}}</tool>',
        "<final>Done.</final>",
    ])

    assert agent.ask("Try the tool") == "Done."
    assert agent.current_task_state.tool_steps == 1


def test_agent_loop_reserves_a_final_answer_after_tool_budget_is_exhausted(tmp_path):
    (tmp_path / "facts.txt").write_text("one\ntwo\nthree\nfour\nfive\nsix\n", encoding="utf-8")
    tool_outputs = [
        f'<tool>{{"name":"read_file","args":{{"path":"facts.txt","start":{line},"end":{line}}}}}</tool>'
        for line in range(1, 7)
    ]
    agent = build_agent(
        tmp_path,
        [*tool_outputs, "<final>All six facts were inspected.</final>"],
        max_steps=6,
    )

    answer = agent.ask("Inspect all facts and summarize them")

    assert answer == "All six facts were inspected."
    assert agent.current_task_state.status == "completed"
    assert agent.current_task_state.tool_steps == 6
    assert agent.current_task_state.attempts == 7
    trace_path = agent.run_store.trace_path(agent.current_task_state)
    trace_events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    assert any(
        event["event"] == "model_requested" and event.get("purpose") == "finalization"
        for event in trace_events
    )


def test_agent_loop_persists_model_failure_before_reraising(tmp_path):
    class FailingModelClient:
        supports_prompt_cache = False
        last_completion_metadata = {
            "stop_reason": "max_tokens",
            "content_block_types": ["thinking"],
        }

        def complete(self, *args, **kwargs):
            raise RuntimeError(
                "Anthropic-compatible response ended before a text block "
                "(stop_reason=max_tokens, content_types=thinking)"
            )

    agent = build_agent(tmp_path, [])
    agent.model_client = FailingModelClient()

    with pytest.raises(RuntimeError, match="ended before a text block"):
        agent.ask("Inspect the tests")

    state = agent.current_task_state
    assert state.status == "failed"
    assert state.stop_reason == "model_error"
    assert state.attempts == 1
    assert agent.run_store.task_state_path(state).exists()
    assert agent.run_store.report_path(state).exists()
    report = agent.run_store.load_report(state.run_id)
    assert report["stop_reason"] == "model_error"
    assert report["prompt_metadata"]["stop_reason"] == "max_tokens"


@pytest.mark.parametrize("stage, tool_steps", [("model", 0), ("tool", 1), ("after_write", 1)])
def test_agent_loop_persists_interrupt_and_accepts_next_turn(tmp_path, monkeypatch, stage, tool_steps):
    outputs = ["<final>Done.</final>"]
    if stage == "tool":
        outputs.insert(0, '<tool>{"name":"list_files","args":{"path":"."}}</tool>')
    elif stage == "after_write":
        outputs.insert(0, '<tool>{"name":"write_file","args":{"path":"new.txt","content":"demo"}}</tool>')
    agent = build_agent(tmp_path, outputs)

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if stage == "model":
            patch.setattr(agent.model_client, "complete", interrupt)
        elif stage == "tool":
            patch.setattr(agent, "execute_tool", interrupt)
        else:
            write_file = agent.tools["write_file"]["run"]

            def write_then_interrupt(args):
                write_file(args)
                raise KeyboardInterrupt

            patch.setitem(agent.tools["write_file"], "run", write_then_interrupt)
        with pytest.raises(KeyboardInterrupt):
            agent.ask("Inspect the project")

    state = agent.current_task_state
    assert state.status == "stopped"
    assert state.stop_reason == "interrupted"
    assert state.tool_steps == tool_steps
    assert agent.run_store.load_task_state(state) == state.to_dict()
    assert agent.run_store.load_report(state)["stop_reason"] == "interrupted"
    checkpoint = agent.current_checkpoint()
    assert checkpoint["checkpoint_id"] == state.checkpoint_id
    assert checkpoint["next_step"] == "Resume from the latest checkpoint and continue the task."
    events = run_trace(agent)
    tools = [event for event in events if event["event"] == "tool_executed"]
    assert len(tools) == tool_steps
    if tools:
        tool, = tools
        assert tool["tool_status"] == tool["tool_error_code"] == "interrupted"
        assert tool["result"] == "interrupted by user"
        history = agent.session["history"][-1]
        assert history["role"] == "tool" and history["content"] == "error: interrupted by user"
        assert (history["name"], history["args"]) == (tool["name"], tool["args"])
        assert history["side_effects"] is (stage == "after_write")
        assert history["workspace_changed"] is tool["workspace_changed"]
    if stage == "after_write":
        assert tool["workspace_changed"] is True
        assert "created:new.txt" in tool["diff_summary"]
    result = replay(agent.run_store, state.run_id)
    assert result["ok"], result["problems"]
    created, = [event for event in events if event["event"] == "checkpoint_created" and event["trigger"] == "interrupted"]
    finished, = [event for event in events if event["event"] == "run_finished"]
    assert created["checkpoint_id"] == finished["checkpoint_id"] == state.checkpoint_id
    assert finished["stop_reason"] == "interrupted"

    assert agent.ask("Continue") == "Done."
    assert agent.current_task_state.status == "completed"
    assert agent.current_task_state.stop_reason == "final_answer_returned"


@pytest.mark.parametrize("stage", ["record", "notify", "emit_trace"])
def test_interrupt_after_tool_returns_records_result_once(tmp_path, monkeypatch, stage):
    agent = build_agent(tmp_path, ['<tool>{"name":"list_files","args":{"path":"."}}</tool>'])

    if stage == "record":
        record = agent.record

        def record_then_interrupt(item):
            record(item)
            if item["role"] == "tool":
                monkeypatch.setattr(agent, "record", record)
                raise KeyboardInterrupt

        monkeypatch.setattr(agent, "record", record_then_interrupt)
    elif stage == "emit_trace":
        emit_trace = agent.emit_trace

        def trace_then_interrupt(state, event, payload):
            result = emit_trace(state, event, payload)
            if event == "tool_executed":
                monkeypatch.setattr(agent, "emit_trace", emit_trace)
                raise KeyboardInterrupt
            return result

        monkeypatch.setattr(agent, "emit_trace", trace_then_interrupt)
    else:
        def interrupt_on_tool_event(event, payload):
            if event == "tool_executed":
                agent.event_listener = None
                raise KeyboardInterrupt

        agent.event_listener = interrupt_on_tool_event

    with pytest.raises(KeyboardInterrupt):
        agent.ask("Inspect the project")

    history, = [item for item in agent.session["history"] if item["role"] == "tool"]
    tool, = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    assert tool["tool_status"] == "ok"
    assert "README.md" in history["content"]
    assert tool["result"] == history["content"]
    state = agent.current_task_state
    report = agent.run_store.load_report(state)
    assert (report["status"], report["stop_reason"]) == ("stopped", "interrupted")
    result = replay(agent.run_store, state.run_id)
    assert result["ok"], result["problems"]


def test_interrupted_patch_replays_and_continues_without_workspace_mismatch(tmp_path, tracked_file, monkeypatch):
    agent = build_agent(tmp_path, [
        '<tool name="patch_file" path="hello.txt"><old_text>alpha</old_text><new_text>beta</new_text></tool>',
        '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
        "<final>Done.</final>",
    ])
    patch_file = agent.tools["patch_file"]["run"]

    def patch_then_interrupt(args):
        patch_file(args)
        raise KeyboardInterrupt

    monkeypatch.setitem(agent.tools["patch_file"], "run", patch_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        agent.ask("Patch")

    assert tracked_file.read_text(encoding="utf-8") == "beta"
    problems = replay(agent.run_store, agent.current_task_state.run_id)["problems"]
    assert not any(problems.values()), problems

    assert agent.ask("Continue") == "Done."
    events = run_trace(agent)
    assert [event["name"] for event in events if event["event"] == "tool_executed"] == ["list_files"]
    assert all(event["event"] != "runtime_identity_mismatch" for event in events)


def test_interrupt_during_write_approval_records_one_interrupted_tool(tmp_path, monkeypatch):
    agent = build_agent(tmp_path, [
        '<tool>{"name":"write_file","args":{"path":"new.txt","content":"demo"}}</tool>',
    ], approval_policy="ask")

    def interrupt(prompt, timeout):
        raise KeyboardInterrupt

    monkeypatch.setattr("bale.runtime.read_approval_answer", interrupt)
    with pytest.raises(KeyboardInterrupt):
        agent.ask("Write new.txt")

    state = agent.current_task_state
    assert state.status == "stopped"
    assert state.stop_reason == "interrupted"
    assert state.tool_steps == 1
    tool, = [event for event in run_trace(agent) if event["event"] == "tool_executed"]
    assert (tool["name"], tool["tool_status"]) == ("write_file", "interrupted")
    assert not (tmp_path / "new.txt").exists()
    problems = replay(agent.run_store, state.run_id)["problems"]
    assert not any(problems.values()), problems


def test_report_failure_preserves_original_interrupt(tmp_path, monkeypatch):
    agent = build_agent(tmp_path, [])
    original = KeyboardInterrupt()

    def interrupt(*args, **kwargs):
        raise original

    def fail_report(task_state, report):
        raise OSError("report write failed")

    monkeypatch.setattr(agent.model_client, "complete", interrupt)
    monkeypatch.setattr(agent.run_store, "write_report", fail_report)
    with pytest.raises(KeyboardInterrupt) as caught:
        agent.ask("Inspect the project")
    assert caught.value is original
