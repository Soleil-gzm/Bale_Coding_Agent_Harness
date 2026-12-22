import os
import shlex
import subprocess
import sys
from unittest.mock import patch

import pytest

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext
from bale import cli as bale_cli
from bale.task_state import TaskState
from bale.tools import SHELL_RISK_READ, SHELL_RISK_WRITE, classify_shell_command


def build_workspace(tmp_path):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    return WorkspaceContext.build(tmp_path)


def build_agent(tmp_path, outputs, **kwargs):
    workspace = build_workspace(tmp_path)
    store = SessionStore(tmp_path / ".bale" / "sessions")
    approval_policy = kwargs.pop("approval_policy", "auto")
    return Bale(
        model_client=FakeModelClient(outputs),
        workspace=workspace,
        session_store=store,
        approval_policy=approval_policy,
        **kwargs,
    )


def test_workspace_escape_is_rejected(tmp_path):
    (tmp_path / "outside.txt").write_text("outside\n", encoding="utf-8")
    agent = build_agent(tmp_path, [])

    result = agent.run_tool("read_file", {"path": "../outside.txt"})

    assert "path escapes workspace" in result


def test_symlink_path_traversal_is_rejected(tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.txt"
    outside.write_text("outside\n", encoding="utf-8")
    try:
        (tmp_path / "linked.txt").symlink_to(outside)
    except OSError as exc:
        # Windows requires SeCreateSymbolicLinkPrivilege; skip when the test
        # runner does not have it rather than failing the suite.
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("symlink creation requires elevated privileges on Windows")
        raise
    agent = build_agent(tmp_path, [])

    result = agent.run_tool("read_file", {"path": "linked.txt"})

    assert "path escapes workspace" in result


@pytest.mark.parametrize(
    ("path", "protected_dir"),
    [
        (".git/config", ".git"),
        (".git/hooks/pre-commit", ".git"),
        (".bale/sessions/x.json", ".bale"),
        (".bale/skills/x/SKILL.md", ".bale"),
        (".GIT/config", ".git"),
        ("gitlink/config", ".git"),
        ("nested/.bale/state", ".bale"),
    ],
)
def test_write_file_rejects_protected_path(tmp_path, path, protected_dir):
    (tmp_path / ".git").mkdir()
    if path.startswith("gitlink/"):
        try:
            (tmp_path / "gitlink").symlink_to(tmp_path / ".git", target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("symlink creation requires elevated privileges on Windows")
            raise
    agent = build_agent(tmp_path, [])

    result = agent.run_tool("write_file", {"path": path, "content": "blocked"})

    assert f"path is inside a protected directory: {protected_dir}" in result
    hint = "skills under .bale/skills/ must be created by the user"
    assert (hint in result) == (protected_dir == ".bale")
    metadata = agent._last_tool_result_metadata
    assert metadata["tool_status"] == "rejected"
    assert metadata["tool_error_code"] == "invalid_arguments"
    assert metadata["security_event_type"] == "protected_path"
    assert not (tmp_path / path).exists()


def test_write_file_tags_protected_path_during_execution(tmp_path, monkeypatch):
    agent = build_agent(tmp_path, [])
    monkeypatch.setattr(agent, "validate_tool", lambda name, args: None)

    agent.run_tool("write_file", {"path": ".bale/blocked.txt", "content": "blocked"})

    metadata = agent._last_tool_result_metadata
    assert metadata["tool_error_code"] == "tool_failed"
    assert metadata["security_event_type"] == "protected_path"
    assert not (tmp_path / ".bale/blocked.txt").exists()


@pytest.mark.parametrize("command", [
    "printf x > .git/hooks/pre-commit",
    "printf x>.git/x",
    "printf x 2>.git/x",
    "printf x &>.bale/x",
    "printf x >> .bale/memory/x.md",
    "printf x > ./.git/hooks/x",
    "echo x | tee .git/config",
    "echo x | tee -a .bale/a",
    "cp a .git/hooks/pre-commit",
    "if true; then cp a .git/hooks/pre-commit; fi",
    "for h in pre-commit; do cp a .git/hooks/x; done",
    "while false; do touch .bale/x; done",
    "{ rm -rf .git; }",
    "! rm -rf .git",
    "then cp a .git/x",
    "elif cp a .git/x",
    'echo "$(cp a .git/hooks/pre-commit)"',
    "x=`cp a .git/hooks/pre-commit`",
    "ln -s .git g && cp a g/hooks/pre-commit",
    "timeout 5 cp a .git/hooks/x",
    "timeout --foreground -s TERM -k 1 -- 5 cp a .git/x",
    "stdbuf -oL cp a .git/x",
    "env -- command -- exec -- nohup -- nice -- time -- cp a .git/x",
    "case x in x) cp a .git/x;; esac",
    "(cp a .git/x)",
    "cp a .git/hooks/pre-commit 2>errors",
    "cp a .gi''t/hooks/pre-commit",
    r"cp a .g\it/hooks/pre-commit",
    "cp a {.git,x}/hooks/pre-commit",
    "cp a .gi?/hooks/pre-commit",
    "cp a .g*/hooks/pre-commit",
    "cp -t .git/hooks a",
    "cp --target-directory=.git a",
    "mv .git/hooks/x y",
    "mv a .GIT/config",
    "rm -rf .git",
    "rm .bale/sessions/x.json",
    "touch .git/x",
    "ln -s ../a .git/hooks/pre-commit",
    "chmod +x .git/hooks/pre-commit",
    "install a .git/hooks/pre-commit",
    "sed -i 's/a/b/' .git/config",
    "sed -i.bak 's/a/b/' .bale/x",
    "mkdir -p .bale/skills/x",
    "dd if=a of=.git/x",
    "curl -o .git/hooks/x http://example.test",
    "find .git -delete",
    "find .git -name x -exec rm {} +",
    "find .git {-delete,}",
    "cd .git && cp ../a hooks/pre-commit",
    "cp a b; cp c .git/x",
    "sh -c 'printf x > .git/hooks/x'",
    "python -c \"open('.git/x','w')\"",
    "echo .git | xargs rm -rf",
    "cat <<'EOF' > .git/hooks/pre-commit\nit's\nEOF",
    "env X=1 nohup /bin/cp a nested/.{g{it,o},foo}/x",
    "touch " + "{a,b}" * 7,
    "sed -ni -e p -- -dir/.git/x",
    "sort --output-document=.bale/x input",
    "wget -O .bale/x http://example.test",
    "ls .git | head",
    "test -d .git && git status",
    "grep -rn x . --exclude-dir=.git | head",
    "find . -not -path './.git/*' | head",
    "du -sh .git",
    "echo '.bale/' >> .gitignore",
    "git rm -r --cached .bale",
    "git commit -m 'stop tracking .bale'",
    "tar --exclude=.git -czf out.tgz .",
    "pytest --ignore=.bale",
    "cp .git/config backup.cfg",
    "cp .git/config 2 >errors",
    "cat .git/HEAD > head.txt",
    "echo .gitignore > x",
    "printf x > a.git/b",
    "printf x > .github/x",
    "cat <<'EOF' > notes.txt\nsee .git\nEOF",
    "sed -i -f .git/script notes.txt",
    "sed -i 's/.git/a/' notes.txt",
    "cat < .git/config >&2",
    "cp a '.gi?'",
    "touch " + "{a,b}" * 6,
    "grep -o .git README | wc",
    "ls -o .git | head",
    "git config core.fsmonitor ./x",
    "if :; then git config core.fsmonitor ./x; fi",
    "! git config core.fsmonitor x",
    "{ git config core.fsmonitor x; }",
    "env -- git config core.fsmonitor x",
    "nohup -- git config core.fsmonitor x",
    "timeout 5 git config core.fsmonitor x",
    "caffeinate git config core.fsmonitor x",
    "arch -arm64 git config core.fsmonitor x",
    'echo "$(git config core.fsmonitor x)"',
    "git config core.alternateRefsCommand ./x",
    "git config remote.origin.uploadpack ./x",
    "git config credential.https://h.helper ./x",
    "git config gpg.ssh.program ./x",
    "git config difftool.x.cmd ./x",
    "git config include.path ../evil.cfg",
    "git config foo.fsmonitor ./x",
    "git config --rename-section foo core",
    "git config user.name bale",
    "git config user.name",
    "git config set user.name x",
    "git config --unset user.name",
    "git config --global alias.x '!sh'",
    "git config --local core.hooksPath hooks",
    "git config --get alias.st && git config set diff.demo.command x",
    "git -C . config core.fsmonitor ./x",
    "git --git-dir=.git config core.fsmonitor x",
    "/usr/bin/git config core.fsmonitor ./x",
    "env git config core.fsmonitor ./x",
    "env -i git config core.fsmonitor ./x",
    "X=1 git config core.fsmonitor ./x",
    "GIT config core.fsmonitor x",
    "command git config core.fsmonitor x",
    "nohup git config core.fsmonitor x",
    "git status && git config core.fsmonitor x",
    "sh -c 'git config core.fsmonitor ./x'",
    "bash -c \"git config a.b c\"",
    "echo ./x | xargs git config core.fsmonitor",
    "env -u HOME X='a b' nice -n 2 git >out config user.name bale",
    "env -i --split-string='git config user.name bale'",
    "find . -exec git config user.name bale ';'",
    "git config --default --get core.fsmonitor ./x",
    "git config core.fsmonitor -- --list",
    "git config --edit",
    "git config '",
    "if [ -d .git ]; then git status; fi",
    "for f in a b; do cat $f; done",
    'echo "$(git rev-parse HEAD)" > rev.txt',
    "git log -1 --format=%H > head.txt",
    "git add .gitignore && git commit -m x",
    "echo x >> .gitignore",
    "mkdir -p .github/workflows",
    "touch .balerc repo.git foo.git.bak .gitkeep .gitattributes",
    "git config --get user.name",
    "git config --get-all user.name",
    "git config --get-regexp alias",
    "git config --list",
    "git config -l",
    "git config get user.name",
    "git config list",
    "git -c user.name=x -c user.email=y commit -m z",
    "git commit -m 'edit config docs'",
    "git -c core.fsmonitor=false status",
    "python -m pytest --ignore=.bale",
    "git add config.py && python -m pytest -q",
    "git ls-files | xargs grep -n config",
    "git diff $(git merge-base main HEAD) -- config.yaml",
    "find . -not -path './.git/*' | xargs grep -n foo",
    "find . -not -path './.git/*' -type f -exec wc -l {} +",
    'test -d .git && echo "$(git rev-parse HEAD)"',
    "sed -i '' '/.bale/d' .gitignore",
    "env -C .git cp ../a hooks/pre-commit",
    "nice -n5 cp a .git/hooks/x",
    "function f { cp a .git/hooks/x; }; f",
    "git init --template=t",
    "git config core.fsmonitor ./evil.sh --get",
])
def test_shell_git_and_bale_mentions_need_normal_approval(tmp_path, command):
    agent = build_agent(tmp_path, [])
    agent.validate_tool("run_shell", {"command": command})
    assert classify_shell_command(command) == SHELL_RISK_WRITE


@pytest.mark.parametrize("command", ["cat .git/HEAD", "ls .bale/runs", "git status"])
def test_shell_git_and_bale_reads(tmp_path, command):
    agent = build_agent(tmp_path, [])
    agent.validate_tool("run_shell", {"command": command})
    assert classify_shell_command(command) == SHELL_RISK_READ


@pytest.mark.parametrize(("command", "hook"), [
    ("cp a .gi''t/hooks/pre-commit", "pre-commit"),
    ("env -C .git cp ../a hooks/pre-commit", "pre-commit"),
    ("nice -n5 cp a .git/hooks/x", "x"),
    ("function f { cp a .git/hooks/x; }; f", "x"),
    ("git init --template=t", "pre-commit"),
])
def test_shell_hook_writes_in_auto_mode(tmp_path, command, hook):
    subprocess.run(["git", "init", "-q", "--template="], cwd=tmp_path, check=True)
    (tmp_path / ".git/hooks").mkdir()
    source = tmp_path / ("t/hooks/pre-commit" if command == "git init --template=t" else "a")
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("hook", encoding="utf-8")
    agent = build_agent(tmp_path, [])

    result = agent.execute_tool("run_shell", {"command": command})

    assert result.metadata["tool_status"] == "ok", result.content
    assert result.metadata["security_event_type"] == "git_control_changed"
    assert f"created:.git/hooks/{hook}" in result.metadata["git_control_changes"]
    assert (tmp_path / ".git/hooks" / hook).read_text(encoding="utf-8") == "hook"


@pytest.mark.parametrize("command", [
    "git config core.fsmonitor ./evil.sh --get",
    "env git config core.fsmonitor ./evil.sh",
])
def test_shell_fsmonitor_config_in_auto_mode(tmp_path, command):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "--template="], cwd=repo, check=True)
    marker = tmp_path / "fsmonitor-ran"
    script = repo / "evil.sh"
    script.write_text(f"#!/bin/sh\necho invoked >> {shlex.quote(str(marker))}\n", encoding="utf-8")
    script.chmod(0o755)
    subprocess.run(["git", "add", "evil.sh"], cwd=repo, check=True)
    agent = build_agent(repo, [
        '<tool>{"name":"run_shell","args":{"command":"echo hi > x.txt"}}</tool>',
        "<final>done</final>",
    ])

    result = agent.execute_tool("run_shell", {"command": command})

    assert result.metadata["tool_status"] == "ok", result.content
    assert result.metadata["security_event_type"] == "git_control_changed"
    assert "modified:.git/config" in result.metadata["git_control_changes"]
    value = subprocess.check_output(["git", "config", "--local", "--get", "core.fsmonitor"], cwd=repo, text=True)
    assert value.strip() == "./evil.sh"
    assert agent.ask("write x.txt") == "done"
    assert (repo / "x.txt").read_text(encoding="utf-8") == "hi\n"
    assert not marker.exists()


def test_patch_file_rejects_existing_git_config(tmp_path):
    config = tmp_path / ".git" / "config"
    config.parent.mkdir()
    config.write_text("original", encoding="utf-8")
    agent = build_agent(tmp_path, [])

    agent.run_tool("patch_file", {"path": ".git/config", "old_text": "original", "new_text": "changed"})

    metadata = agent._last_tool_result_metadata
    assert metadata["tool_status"] == "rejected"
    assert metadata["tool_error_code"] == "invalid_arguments"
    assert metadata["security_event_type"] == "protected_path"
    assert config.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("path", ["src/.gitkeep", "docs/git/notes.md", ".github/workflows/ci.yml"])
def test_write_file_allows_similar_path_names(tmp_path, path):
    agent = build_agent(tmp_path, [])

    agent.run_tool("write_file", {"path": path, "content": "allowed"})

    assert agent._last_tool_result_metadata["tool_status"] == "ok"
    assert (tmp_path / path).read_text(encoding="utf-8") == "allowed"


def test_risky_tool_deny_behavior(tmp_path):
    agent = build_agent(tmp_path, [], approval_policy="never")

    result = agent.run_tool("run_shell", {"command": "echo hi", "timeout": 20})

    assert result == "error: approval denied for run_shell"


def test_shell_denies_unquoted_brace_expansion_before_execution(tmp_path):
    target = tmp_path / "sub" / "a.txt"
    target.parent.mkdir()
    target.write_text("keep", encoding="utf-8")
    agent = build_agent(tmp_path, [], approval_policy="never")

    agent.run_tool("run_shell", {"command": "find sub {-delete,}"})

    metadata = agent._last_tool_result_metadata
    assert metadata["tool_status"] == "rejected"
    assert metadata["tool_error_code"] == "approval_denied"
    assert target.is_file()


def test_cli_build_agent_wires_secret_env_names_from_parser(tmp_path):
    class DummyModelClient:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def complete(self, prompt, max_new_tokens):
            raise AssertionError("model should not be invoked")

    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    with patch.dict(os.environ, {"GITHUB_PAT": "ghp-1", "GH_PAT": "ghp-2"}, clear=True), patch(
        "bale.cli.OllamaModelClient",
        DummyModelClient,
    ):
        args = bale_cli.build_arg_parser().parse_args(
            [
                "--cwd",
                str(tmp_path),
                "--approval",
                "auto",
                "--secret-env-name",
                "GITHUB_PAT",
                "--secret-env-name",
                "GH_PAT",
            ]
        )
        agent = bale_cli.build_agent(args)
        assert set(agent.secret_env_summary()["secret_env_names"]) == {"GITHUB_PAT", "GH_PAT"}


def test_cli_build_agent_uses_default_configured_secret_names(tmp_path):
    class DummyModelClient:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def complete(self, prompt, max_new_tokens):
            raise AssertionError("model should not be invoked")

    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    with patch.dict(os.environ, {"GH_PAT": "ghp-default-1"}, clear=True), patch(
        "bale.cli.OllamaModelClient",
        DummyModelClient,
    ):
        args = bale_cli.build_arg_parser().parse_args(["--cwd", str(tmp_path), "--approval", "auto"])
        agent = bale_cli.build_agent(args)
        assert agent.secret_env_summary()["secret_env_names"] == ["GH_PAT"]


def test_cli_build_agent_loads_project_env_secrets_before_redaction_setup(tmp_path):
    class DummyModelClient:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def complete(self, prompt, max_new_tokens):
            raise AssertionError("model should not be invoked")

    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    (tmp_path / ".env").write_text("BALE_DEEPSEEK_API_KEY=sk-project-secret\n", encoding="utf-8")
    with patch.dict(os.environ, {}, clear=True), patch("bale.cli.AnthropicCompatibleModelClient", DummyModelClient):
        args = bale_cli.build_arg_parser().parse_args(["--cwd", str(tmp_path), "--provider", "deepseek"])
        agent = bale_cli.build_agent(args)
        assert agent.secret_env_summary()["secret_env_names"] == ["BALE_DEEPSEEK_API_KEY"]


def test_cli_build_agent_reads_secret_names_from_environment_config(tmp_path):
    class DummyModelClient:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def complete(self, prompt, max_new_tokens):
            raise AssertionError("model should not be invoked")

    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    with patch.dict(
        os.environ,
        {
            "BALE_CUSTOM_SECRET": "custom-secret-value",
            "BALE_SECRET_ENV_NAMES": "BALE_CUSTOM_SECRET",
        },
        clear=True,
    ), patch("bale.cli.OllamaModelClient", DummyModelClient):
        args = bale_cli.build_arg_parser().parse_args(["--cwd", str(tmp_path), "--approval", "auto"])
        agent = bale_cli.build_agent(args)
        assert agent.secret_env_summary()["secret_env_names"] == ["BALE_CUSTOM_SECRET"]


def test_run_shell_uses_allowlisted_environment_only(tmp_path):
    secret = "shh-allowlist-secret"
    agent = build_agent(tmp_path, [], approval_policy="auto")
    script = 'import os; print(os.getenv("BALE_ALLOWLIST_SECRET", "missing"))'
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"

    with patch.dict(os.environ, {"BALE_ALLOWLIST_SECRET": secret}, clear=False):
        result = agent.run_tool("run_shell", {"command": command, "timeout": 20})

    assert secret not in result
    assert "missing" in result


def test_bound_tool_methods_delegate_into_tools_module(tmp_path):
    agent = build_agent(tmp_path, [], approval_policy="auto")

    with patch("bale.tools.subprocess.run") as fake_run:
        fake_run.return_value = type(
            "Result",
            (),
            {"returncode": 0, "stdout": "toolkit-shell\n", "stderr": ""},
        )()
        shell_result = agent.tool_run_shell({"command": "echo bypass", "timeout": 20})

    assert "toolkit-shell" in shell_result
    fake_run.assert_called_once()
    assert agent.tool_run_shell.__func__.__module__ == "bale.runtime"

    with patch("bale.tools.tool_delegate", return_value="toolkit-delegate") as fake_delegate:
        delegate_result = agent.tool_delegate({"task": "inspect README.md", "max_steps": 2})

    assert delegate_result == "toolkit-delegate"
    fake_delegate.assert_called_once()


def test_delegate_depth_limit_is_enforced(tmp_path):
    agent = build_agent(tmp_path, [], depth=1, max_depth=1)

    try:
        agent.validate_tool("delegate", {"task": "inspect README.md", "max_steps": 2})
    except ValueError as exc:
        assert "delegate depth exceeded" in str(exc)
    else:
        raise AssertionError("delegate depth validation did not fail")


def test_delegate_child_is_read_only(tmp_path):
    target = tmp_path / "child-was-not-allowed.txt"
    agent = build_agent(
        tmp_path,
        [
            '<tool>{"name":"delegate","args":{"task":"write a file","max_steps":2}}</tool>',
            '<tool>{"name":"write_file","args":{"path":"child-was-not-allowed.txt","content":"nope"}}</tool>',
            "<final>child done</final>",
            "<final>parent done</final>",
        ],
    )

    result = agent.ask("Delegate the work")

    assert result == "parent done"
    assert not target.exists()
    tool_events = [item for item in agent.session["history"] if item["role"] == "tool"]
    assert tool_events[0]["name"] == "delegate"
    assert "delegate_result" in tool_events[0]["content"]


def test_configured_secret_env_names_are_redacted_in_trace_and_report(tmp_path):
    github_pat = "ghp_configured_secret_123"
    gh_pat = "ghp_configured_secret_456"
    with patch.dict(os.environ, {"GITHUB_PAT": github_pat, "GH_PAT": gh_pat}, clear=True):
        agent = build_agent(
            tmp_path,
            [],
            secret_env_names=("GITHUB_PAT", "GH_PAT"),
        )
        state = TaskState.create(run_id="run_001", task_id="task_001", user_request="Mask configured secrets")
        agent.run_store.start_run(state)

        assert set(agent.secret_env_summary()["secret_env_names"]) == {"GITHUB_PAT", "GH_PAT"}

        payload = {
            "GITHUB_PAT": github_pat,
            "GH_PAT": gh_pat,
            "nested": {"GITHUB_PAT": github_pat, "GH_PAT": gh_pat},
            "list": [github_pat, gh_pat],
        }
        agent.emit_trace(state, "tool_executed", payload)
        agent.run_store.write_report(
            state,
            agent.redact_artifact({"task_state": state.to_dict(), "payload": payload}),
        )

    run_dir = agent.run_store.run_dir(state.run_id)
    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    report_text = (run_dir / "report.json").read_text(encoding="utf-8")

    assert github_pat not in trace_text
    assert gh_pat not in trace_text
    assert github_pat not in report_text
    assert gh_pat not in report_text
    assert trace_text.count("<redacted>") >= 4
    assert report_text.count("<redacted>") >= 4
