import os
import shutil
import subprocess
import sys

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale.gitsafe import safe_git_argv


pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="需要 Git")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, timeout=5)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("a\n")
    (tmp_path / ".gitattributes").write_text("a.txt filter=ev\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Bale", "-c", "user.email=bale@example.org", "commit", "-qm", "init")
    return tmp_path


def arm(repo, marker):
    """设上 status 路径上会执行程序的配置，程序一跑就往 marker 里追加一行。"""
    evil = repo / "evil.sh"
    evil.write_text(f"#!/bin/sh\necho \"$*\" >> {marker}\nexit 1\n")
    evil.chmod(0o755)
    git(repo, "config", "core.fsmonitor", f"{evil} fsmonitor")
    git(repo, "config", "filter.ev.clean", f"{evil} clean")
    hook = repo / ".git/hooks/post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho hook >> {marker}\n")
    hook.chmod(0o755)
    os.utime(repo / "a.txt")


@pytest.mark.skipif(sys.platform == "win32", reason="git does not execute .sh hooks on Windows without a shell shim")
def test_plain_git_status_runs_the_configured_programs(repo, tmp_path_factory):
    # 对照组：证明 arm() 设的东西在普通 git status 下确实会执行。
    marker = tmp_path_factory.mktemp("marker") / "ran"
    arm(repo, marker)
    subprocess.run(["git", "status", "--short"], cwd=repo, capture_output=True, timeout=10)
    assert set(marker.read_text().split()) >= {"fsmonitor", "clean", "hook"}


def test_workspace_build_runs_no_configured_program(repo, tmp_path_factory):
    marker = tmp_path_factory.mktemp("marker") / "ran"
    arm(repo, marker)
    (repo / "new.txt").touch()

    status = WorkspaceContext.build(repo).status

    assert not marker.exists()
    assert "?? new.txt" in status.splitlines()


def test_agent_turns_run_no_configured_program(repo, tmp_path_factory):
    marker = tmp_path_factory.mktemp("marker") / "ran"
    arm(repo, marker)
    agent = Bale(
        model_client=FakeModelClient([
            '<tool>{"name":"run_shell","args":{"command":"echo hi > x.txt"}}</tool>',
            "<final>done</final>",
            "<final>done again</final>",
        ]),
        workspace=WorkspaceContext.build(repo),
        session_store=SessionStore(repo / ".bale" / "sessions"),
        approval_policy="auto",
    )

    assert agent.ask("Write x.txt") == "done"
    assert (repo / "x.txt").read_text() == "hi\n"
    assert agent.ask("Finish") == "done again"
    assert not marker.exists()


def test_safe_git_argv_overrides_each_filter_once(repo):
    git(repo, "config", "filter.lfs.clean", "./missing-clean")
    git(repo, "config", "filter.lfs.required", "true")
    git(repo, "config", "filter.a.b.process", "./missing-process")
    args = ["status", "--short"]

    argv = safe_git_argv(args, repo)
    assert argv[:2] == ["git", "--no-pager"]
    assert argv[-len(args):] == args
    options = argv[2:-len(args)]
    assert options[::2] == ["-c"] * len(options[1::2])
    expected = ["core.fsmonitor=false", "core.hooksPath=/dev/null", "log.showSignature=false"]
    for driver in ("lfs", "a.b"):
        expected.extend(f"filter.{driver}.{key}" for key in ("clean=", "smudge=", "process=", "required=false"))
    assert sorted(options[1::2]) == sorted(expected)
