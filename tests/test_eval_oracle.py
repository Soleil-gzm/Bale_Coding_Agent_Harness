"""Tests for the oracle command executor and JUnit parser (E1 commit 2)."""

import os
import sys
from pathlib import Path

import pytest

from bale_harness.eval import OracleError, OracleSpec, evaluate_oracle, parse_junit
from bale_harness.eval.oracle import (
    HostCommandRunner,
    SandboxCommandRunner,
    build_eval_env,
    evaluate_group,
    run_command,
)

PY = [sys.executable, "-m", "pytest", "-q"]
BUGGY = "def total(price, qty):\n    return price * qty\n"
FIXED = "def total(price, qty, discount=0):\n    return price * qty - discount\n"
TESTS = (
    "import pricing\n\n"
    "def test_f2p_discount():\n"
    "    assert pricing.total(100, 2, discount=10) == 190\n\n"
    "def test_p2p_basic():\n"
    "    assert pricing.total(10, 3) == 30\n"
)
F2P_NODE = "tests/test_pricing.py::test_f2p_discount"
P2P_NODE = "tests/test_pricing.py::test_p2p_basic"


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_workspace(tmp_path: Path, fixed: bool = False) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _write(ws, "pricing.py", FIXED if fixed else BUGGY)
    _write(ws, "tests/test_pricing.py", TESTS)
    return ws


def _spec() -> OracleSpec:
    return OracleSpec(
        f2p=[PY + [F2P_NODE]],
        p2p=[PY + [P2P_NODE]],
        hidden=[],
    )


def test_pristine_f2p_fails_p2p_passes(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    evidence = tmp_path / "evidence"

    result = evaluate_oracle(_spec(), ws, evidence, env=build_eval_env(), timeout_s=60)

    assert result.f2p.status == "failed"
    assert result.p2p.status == "passed"
    assert result.hidden.status == "passed"
    assert not result.all_passed


def test_fixed_workspace_all_pass(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    evidence = tmp_path / "evidence"

    result = evaluate_oracle(_spec(), ws, evidence, env=build_eval_env(), timeout_s=60)

    assert result.f2p.status == "passed"
    assert result.p2p.status == "passed"
    assert result.all_passed


def test_missing_expected_node_is_error(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    evidence = tmp_path / "evidence"

    group = evaluate_group(
        [PY + [P2P_NODE]],
        expected_ids={"does/not/exist.py::test_missing"},
        verification_dir=ws,
        evidence_dir=evidence,
        name="p2p",
        env=build_eval_env(),
        timeout_s=60,
    )

    assert group.status == "error"
    assert group.missing == 1


def test_parse_junit_failure_is_failed_even_without_exit_code(tmp_path: Path) -> None:
    xml = tmp_path / "result.xml"
    xml.write_text(
        '<?xml version="1.0"?>'
        "<testsuites><testsuite>"
        '<testcase classname="tests.test_x" name="test_a" '
        'file="tests/test_x.py" line="1">'
        "<failure>boom</failure></testcase>"
        '<testcase classname="tests.test_x" name="test_b" '
        'file="tests/test_x.py" line="5"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )

    cases = parse_junit(xml)

    by_id = {c.node_id: c.status for c in cases}
    assert by_id["tests/test_x.py::test_a"] == "failed"
    assert by_id["tests/test_x.py::test_b"] == "passed"


def test_parse_junit_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(OracleError):
        parse_junit(tmp_path / "nope.xml")


def test_run_command_timeout(tmp_path: Path) -> None:
    log = tmp_path / "log.txt"
    result = run_command(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        cwd=tmp_path,
        env=build_eval_env(),
        timeout_s=0.5,
        log_path=log,
    )

    assert result.timed_out
    assert log.exists()


def test_empty_group_passes(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    evidence = tmp_path / "evidence"

    group = evaluate_group(
        [],
        None,
        verification_dir=ws,
        evidence_dir=evidence,
        name="hidden",
        env=build_eval_env(),
    )

    assert group.status == "passed"
    assert group.total == 0


def test_relative_evidence_dir_still_finds_junit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    monkeypatch.chdir(tmp_path)

    group = evaluate_group(
        [PY + ["tests/test_pricing.py"]],
        None,
        verification_dir=ws,
        evidence_dir=Path("relative-evidence"),
        name="f2p",
        env=build_eval_env(),
    )

    assert group.status == "passed", group.error
    assert (tmp_path / "relative-evidence" / "f2p_0.xml").is_file()


class FakeSandbox:
    """Minimal sandbox that writes mocked JUnit via a simulated bind mount."""

    def __init__(self, xml_body: str, evidence_dir: Path) -> None:
        self.xml_body = xml_body
        self.evidence_dir = evidence_dir
        self.calls: list[tuple[list[str], str]] = []
        self.envs: list[dict[str, str] | None] = []

    async def run(self, command, *, cwd=".", timeout_s=120.0, extra_env=None):
        self.calls.append((list(command), str(cwd)))
        self.envs.append(dict(extra_env) if extra_env is not None else None)
        junit_arg = next(a for a in command if a.startswith("--junitxml="))
        container_path = junit_arg.split("=", 1)[1]
        # Simulate the /bale-evidence bind mount writing back to the host dir.
        relative = container_path.split("/bale-evidence/", 1)[1]
        host_path = self.evidence_dir / relative
        host_path.parent.mkdir(parents=True, exist_ok=True)
        host_path.write_text(self.xml_body, encoding="utf-8")
        from bale_harness.agent.sandbox import ExecResult

        return ExecResult(command=list(command), exit_code=0, stdout="ok", stderr="")


def _junit_xml() -> str:
    return (
        '<?xml version="1.0"?><testsuites><testsuite>'
        '<testcase classname="tests.test_pricing" name="test_f2p_discount" '
        'file="tests/test_pricing.py" line="1"/>'
        "</testsuite></testsuites>"
    )


def test_sandbox_runner_maps_junit_path_and_is_used(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    evidence = tmp_path / "evidence"
    sandbox = FakeSandbox(_junit_xml(), evidence)
    runner = SandboxCommandRunner(sandbox, evidence_dir=evidence)

    group = evaluate_group(
        [["python", "-m", "pytest", "-q"]],
        None,
        verification_dir=ws,
        evidence_dir=evidence,
        name="f2p",
        env=build_eval_env(),
        runner=runner,
    )

    assert group.status == "passed"
    assert group.total == 1
    assert len(sandbox.calls) == 1
    command = sandbox.calls[0][0]
    junit_arg = next(a for a in command if a.startswith("--junitxml="))
    assert "/bale-evidence/f2p_0.xml" in junit_arg
    # Host-side evidence is written back for the harness to parse.
    assert (evidence / "f2p_0.xml").is_file()
    assert (evidence / "f2p_0.log").is_file()


def test_sandbox_runner_does_not_leak_host_path_into_container(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    evidence = tmp_path / "evidence"
    sandbox = FakeSandbox(_junit_xml(), evidence)
    runner = SandboxCommandRunner(sandbox, evidence_dir=evidence)

    host_env = build_eval_env(
        {
            "PATH": r"C:\Windows\System32;C:\Python311",
            "HOME": r"C:\Users\someone",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    evaluate_group(
        [["python", "-m", "pytest", "-q"]],
        None,
        verification_dir=ws,
        evidence_dir=evidence,
        name="f2p",
        env=host_env,
        runner=runner,
    )

    passed_env = sandbox.envs[0]
    assert passed_env is not None
    assert "PATH" not in passed_env  # host PATH must not shadow image toolchain
    assert "HOME" not in passed_env
    assert passed_env.get("PYTHONIOENCODING") == "utf-8"


def test_sandbox_runner_makes_evidence_writable_for_container(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    evidence.mkdir(mode=0o700)

    SandboxCommandRunner(FakeSandbox(_junit_xml(), evidence), evidence_dir=evidence)

    # The oracle container (uid 10001) needs write access to this bind mount.
    # Windows ignores POSIX mode bits, so only assert on POSIX filesystems.
    if os.name == "posix":
        assert evidence.stat().st_mode & 0o022


def test_sandbox_runner_rejects_junit_outside_evidence(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    runner = SandboxCommandRunner(
        FakeSandbox(_junit_xml(), evidence), evidence_dir=evidence
    )
    outside = tmp_path / "elsewhere" / "result.xml"

    with pytest.raises(ValueError):
        runner.map_junit_path(outside)


def test_host_runner_is_default_and_preserves_behaviour(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path, fixed=True)
    result = evaluate_oracle(
        _spec(),
        ws,
        tmp_path / "evidence",
        env=build_eval_env(),
        runner=HostCommandRunner(),
    )
    assert result.all_passed


def test_sandbox_runner_works_inside_running_event_loop(tmp_path: Path) -> None:
    """Oracle runner is called synchronously from async task runners."""
    evidence = tmp_path / "evidence"
    runner = SandboxCommandRunner(
        FakeSandbox(_junit_xml(), evidence), evidence_dir=evidence
    )

    async def call_oracle() -> None:
        group = evaluate_group(
            [["python", "-m", "pytest", "-q"]],
            None,
            verification_dir=_make_workspace(tmp_path, fixed=True),
            evidence_dir=evidence,
            name="f2p",
            env=build_eval_env(),
            runner=runner,
        )
        assert group.status == "passed"

    import asyncio

    asyncio.run(call_oracle())
