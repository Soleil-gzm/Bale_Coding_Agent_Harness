import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.gitsafe import diff_git_control, git_control_snapshot


pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="需要 Git")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "README").write_text("demo\n")
    git(repo, "add", "README")
    git(repo, "-c", "user.name=Bale", "-c", "user.email=bale@example.org", "commit", "-qm", "init")
    return repo


@pytest.fixture
def agent(repo):
    return Bale(
        model_client=FakeModelClient([]),
        workspace=WorkspaceContext.build(repo),
        session_store=SessionStore(repo / ".bale" / "sessions"),
        approval_policy="auto",
    )


def test_control_diff(repo):
    hooks = repo / ".git/hooks"
    hook = hooks / "pre-commit"
    hook.touch(mode=0o644)
    before = git_control_snapshot(repo)
    git(repo, "config", "demo.setting", "true")
    nested = hooks / "nested"
    nested.mkdir()
    (nested / "example").touch()
    hook.chmod(0o755)
    (repo / ".git/info/exclude").unlink()
    expected = [
        "created:.git/hooks/nested/example",
        "deleted:.git/info/exclude",
        "modified:.git/config",
    ]
    # 执行位只在 POSIX 上可观测：Windows 的 chmod 只能切只读位，
    # st_mode & 0o111 前后都是 0，快照不会变化。
    if os.name != "nt":
        expected.append("modified:.git/hooks/pre-commit")
    assert diff_git_control(before, git_control_snapshot(repo)) == expected


def test_symlink_digest_tracks_target_name(repo):
    link = repo / ".git/info/attributes"
    target = repo / "attrs"
    target.touch()
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("symlink creation requires elevated privileges on Windows")
        raise
    before = git_control_snapshot(repo)
    target.write_text("updated")
    assert git_control_snapshot(repo) == before
    link.unlink()
    link.symlink_to("missing")
    assert diff_git_control(before, git_control_snapshot(repo)) == ["modified:.git/info/attributes"]


def test_worktree_control_diff(repo, tmp_path):
    worktree = tmp_path / "other"
    git(repo, "worktree", "add", "-q", "--detach", str(worktree))
    gitdir = Path(git(worktree, "rev-parse", "--absolute-git-dir"))
    before = git_control_snapshot(worktree)
    git(repo, "config", "extensions.worktreeConfig", "true")
    git(worktree, "config", "--worktree", "demo.setting", "true")
    # 快照里的路径统一用 as_posix()；git 在 Windows 上返回 C:/...，
    # 直接用 str(Path) 会变成 C:\...，两边格式对不上。
    assert diff_git_control(before, git_control_snapshot(worktree)) == [
        f"created:{gitdir.as_posix()}/config.worktree",
        f"modified:{repo.resolve().as_posix()}/.git/config",
    ]


def assert_report(result, change):
    assert result.metadata["tool_status"] == "ok", result.content
    assert result.metadata["tool_error_code"] == ""
    assert result.metadata["workspace_changed"] is False
    assert result.metadata["diff_summary"] == []
    assert result.metadata["security_event_type"] == "git_control_changed"
    assert result.metadata["git_control_changes"] == [change]
    assert f"warning: this call changed git control files: {change}." in result.content


def test_remote_and_push_report_config(repo, agent, tmp_path):
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", str(remote))
    result = agent.execute_tool("run_shell", {"command": f"git remote add origin {shlex.quote(str(remote))}"})
    assert_report(result, "modified:.git/config")
    assert git(repo, "remote", "get-url", "origin") == str(remote)

    result = agent.execute_tool("run_shell", {"command": "git push -u origin HEAD"})
    assert_report(result, "modified:.git/config")
    branch = git(repo, "symbolic-ref", "--short", "HEAD")
    assert git(repo, "config", f"branch.{branch}.remote") == "origin"
    assert git(remote, "rev-parse", f"refs/heads/{branch}") == git(repo, "rev-parse", "HEAD")


def test_install_hook_reports_creation(repo, agent):
    (repo / "hook").write_text("#!/bin/sh\nexit 0\n")
    (repo / "install_hook.sh").write_text("cp hook .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit\n")
    result = agent.execute_tool("run_shell", {"command": "sh install_hook.sh"})
    assert_report(result, "created:.git/hooks/pre-commit")
    hook = repo / ".git/hooks/pre-commit"
    assert hook.read_bytes() == (repo / "hook").read_bytes()
    assert os.access(hook, os.X_OK)


def test_working_tree_and_index_changes_are_quiet(repo, agent):
    before = git_control_snapshot(repo)
    index = repo / ".git/index"
    previous_index = index.read_bytes()
    os.utime(repo / "README", (1000000000, 1000000000))
    WorkspaceContext.build(repo)
    assert index.read_bytes() != previous_index
    assert git_control_snapshot(repo) == before
    for command in ("echo hi > x.txt", "git status"):
        result = agent.execute_tool("run_shell", {"command": command})
        assert result.metadata["tool_status"] == "ok", result.content
        assert "git_control_changes" not in result.metadata
        assert result.metadata["security_event_type"] == ""


@pytest.mark.parametrize("interrupted", [False, True])
def test_failed_tool_reports_control_changes(repo, agent, monkeypatch, interrupted):
    def run(args):
        (repo / ".git/info/exclude").unlink()
        if interrupted:
            raise KeyboardInterrupt
        raise ValueError("path escapes workspace")

    monkeypatch.setitem(agent.tools["run_shell"], "run", run)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            agent.execute_tool("run_shell", {"command": "git status"})
        metadata = agent.interrupted_tool_metadata
        assert metadata["tool_status"] == "interrupted"
        assert metadata["security_event_type"] == "git_control_changed"
    else:
        result = agent.execute_tool("run_shell", {"command": "git status"})
        metadata = result.metadata
        assert metadata["tool_status"] == "error"
        assert metadata["security_event_type"] == "path_escape"
        assert "warning: this call changed git control files: deleted:.git/info/exclude." in result.content
    assert metadata["git_control_changes"] == ["deleted:.git/info/exclude"]
