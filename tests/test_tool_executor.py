import hashlib
import os
import time

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.tool_executor import ToolExecutor, ToolExecutionResult


def build_agent(tmp_path):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    workspace = WorkspaceContext.build(tmp_path, repo_root_override=tmp_path)
    store = SessionStore(tmp_path / ".bale" / "sessions")
    return Bale(
        model_client=FakeModelClient([]),
        workspace=workspace,
        session_store=store,
        approval_policy="auto",
    )


def test_tool_executor_returns_content_and_metadata_without_side_channel(tmp_path):
    agent = build_agent(tmp_path)

    result = ToolExecutor(agent).execute("read_file", {"path": "README.md", "start": 1, "end": 1})

    assert isinstance(result, ToolExecutionResult)
    assert "# README.md" in result.content
    assert result.metadata["tool_status"] == "ok"
    assert result.metadata["read_only"] is True
    assert result.metadata["workspace_changed"] is False


def test_bale_run_tool_keeps_compatibility_metadata(tmp_path):
    agent = build_agent(tmp_path)

    content = agent.run_tool("read_file", {"path": "README.md", "start": 1, "end": 1})

    assert "# README.md" in content
    assert agent._last_tool_result_metadata["tool_status"] == "ok"


def test_snapshot_prunes_ignored_directories_but_tracks_outputs(tmp_path):
    agent = build_agent(tmp_path)
    for name in (".git", ".venv", "node_modules", ".tox", ".nox", ".mypy_cache", ".gradle", "dist", "build"):
        directory = tmp_path / "project" / name
        directory.mkdir(parents=True)
        (directory / "file").write_bytes(b"data")

    outputs = {"README.md", "project/dist/file", "project/build/file"}
    assert set(agent.capture_workspace_snapshot()) == outputs
    assert set(agent.capture_workspace_snapshot(include_skipped_dirs=True)) == outputs | {
        f"project/{name}/file" for name in ("node_modules", ".tox", ".nox", ".mypy_cache", ".gradle")
    }


def test_shell_snapshot_reports_same_size_rewrite_creation_and_deletion(tmp_path):
    agent = build_agent(tmp_path)
    (tmp_path / "old").write_bytes(b"data")

    result = ToolExecutor(agent).execute("run_shell", {"command": "printf 'edit\\n' > README.md && mv old new"})

    assert result.metadata["diff_summary"] == ["modified:README.md", "created:new", "deleted:old"]


def test_snapshot_reuses_old_hash_and_rehashes_file_with_recent_ctime(tmp_path, monkeypatch):
    agent = build_agent(tmp_path)
    recent = tmp_path / "recent"
    recent.write_bytes(b"recent")
    # 模拟 README 的时间戳已稳定，而 recent 的 mtime 被回拨、ctime 仍在窗口内。
    old_ns = time.time_ns() - 10_000_000_000
    os.utime(recent, ns=(old_ns, old_ns))
    hashed_at_ns = recent.stat().st_ctime_ns
    monkeypatch.setattr(time, "time_ns", lambda: hashed_at_ns)
    before = agent.capture_workspace_snapshot()
    key, digest, _ = agent._snapshot_hash_cache["README.md"]
    agent._snapshot_hash_cache["README.md"] = (key, digest, hashed_at_ns + 10_000_000_000)
    sha256 = hashlib.sha256
    hashed = []

    def count_hash(data):
        hashed.append(data)
        return sha256(data)

    monkeypatch.setattr(hashlib, "sha256", count_hash)
    assert agent.capture_workspace_snapshot() == before
    assert hashed == [b"recent"]


@pytest.mark.parametrize("path", ["node_modules/a.js", ".tox/a"])
def test_shell_reports_write_in_snapshot_skipped_directory(tmp_path, path):
    agent = build_agent(tmp_path)
    (tmp_path / path).parent.mkdir()

    result = ToolExecutor(agent).execute("run_shell", {"command": f"printf x > {path}"})

    assert result.metadata["workspace_changed"] is True
    assert result.metadata["diff_summary"] == [f"created:{path}"]


def test_read_shell_skips_node_modules(tmp_path, monkeypatch):
    agent = build_agent(tmp_path)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/a.js").write_bytes(b"x")
    capture = agent.capture_workspace_snapshot
    snapshots = []

    def record_snapshot(*args, **kwargs):
        snapshot = capture(*args, **kwargs)
        snapshots.append(set(snapshot))
        return snapshot

    monkeypatch.setattr(agent, "capture_workspace_snapshot", record_snapshot)
    result = ToolExecutor(agent).execute("run_shell", {"command": "ls node_modules"})

    assert result.metadata["tool_status"] == "ok"
    assert snapshots == [{"README.md"}, {"README.md"}]


def test_snapshot_keeps_hash_for_skipped_directory(tmp_path, monkeypatch):
    agent = build_agent(tmp_path)
    path = tmp_path / "node_modules/pkg/a.js"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"dependency")
    hashed_at_ns = time.time_ns() + 10_000_000_000
    monkeypatch.setattr(time, "time_ns", lambda: hashed_at_ns)
    before = agent.capture_workspace_snapshot(include_skipped_dirs=True)
    assert "node_modules/pkg/a.js" in before
    sha256 = hashlib.sha256
    hashed = []

    def count_hash(data):
        hashed.append(data)
        return sha256(data)

    monkeypatch.setattr(hashlib, "sha256", count_hash)
    assert "node_modules/pkg/a.js" not in agent.capture_workspace_snapshot()
    assert agent.capture_workspace_snapshot(include_skipped_dirs=True) == before
    assert b"dependency" not in hashed


def test_file_tools_report_explicit_target_in_node_modules(tmp_path):
    executor = ToolExecutor(build_agent(tmp_path))
    path = "node_modules/pkg/index.js"

    write = executor.execute("write_file", {"path": path, "content": "one"})
    assert write.metadata["workspace_changed"] is True
    assert write.metadata["diff_summary"] == [f"created:{path}"]

    patch = executor.execute("patch_file", {"path": path, "old_text": "one", "new_text": "two"})
    assert patch.metadata["diff_summary"] == [f"modified:{path}"]
