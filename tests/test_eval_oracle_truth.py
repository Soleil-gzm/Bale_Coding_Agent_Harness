"""Regression tests for the oracle verdict source of truth (STATUS.md K-1).

A verifier that collects zero testcases, skips everything, or exits non-zero
without trustworthy JUnit must never be scored as a pass. These cases were
observed during the 2026-12-09 review and are kept as anti-regression guards.
"""

import asyncio
from pathlib import Path

import pytest

from bale_harness.eval.oracle import (
    canonical_node_id,
    evaluate_group,
    evaluate_oracle,
)
from bale_harness.eval.runner import run_task
from bale_harness.eval.task import EvalTaskV2, OracleSpec
from bale_harness.providers import FakeProvider

GOLDEN_ROOT = Path(__file__).resolve().parents[1] / "examples" / "eval" / "golden"

_PASS = '<testsuite><testcase classname="tests.test_x" name="test_a"/></testsuite>'
_FAIL = (
    '<testsuite><testcase classname="tests.test_x" name="test_a">'
    "<failure>boom</failure></testcase></testsuite>"
)
_SKIP = (
    '<testsuite><testcase classname="tests.test_x" name="test_a">'
    "<skipped/></testcase></testsuite>"
)
_COLLECT = (
    '<testsuites><testsuite name="pytest" errors="1" tests="0">'
    "</testsuite></testsuites>"
)
_CMD = ["python", "-m", "pytest", "-q", "tests/test_x.py"]


class _FakeRunner:
    """CommandRunner that writes a canned JUnit file and returns a fixed code."""

    name = "fake"

    def __init__(self, xml: str, exit_code: int = 0, write_xml: bool = True) -> None:
        self.xml = xml
        self.exit_code = exit_code
        self.write_xml = write_xml

    def run(self, argv, *, cwd, env, timeout_s):
        junit = next(
            (arg.split("=", 1)[1] for arg in argv if arg.startswith("--junitxml=")),
            None,
        )
        if junit is not None and self.write_xml:
            Path(junit).write_text(self.xml, encoding="utf-8")
        return self.exit_code, "", False, 12


def _group(
    tmp_path: Path,
    xml: str,
    exit_code: int,
    *,
    write_xml: bool = True,
    expected_ids: set[str] | None = None,
):
    return evaluate_group(
        [_CMD],
        expected_ids,
        tmp_path,
        tmp_path,
        "f2p",
        runner=_FakeRunner(xml, exit_code, write_xml),
    )


@pytest.mark.parametrize(
    ("xml", "exit_code", "write_xml", "expected_status"),
    [
        (_COLLECT, 2, True, "error"),
        (_SKIP, 0, True, "error"),
        ("", 2, False, "error"),
        (_FAIL, 1, True, "failed"),
        (_PASS, 3, True, "error"),
    ],
)
def test_collection_problems_are_never_passed(
    tmp_path: Path,
    xml: str,
    exit_code: int,
    write_xml: bool,
    expected_status: str,
) -> None:
    group = _group(tmp_path, xml, exit_code, write_xml=write_xml)

    assert group.status == expected_status
    assert group.status != "passed"


def test_zero_testcases_group_records_why_it_is_an_error(tmp_path: Path) -> None:
    group = _group(tmp_path, _COLLECT, 2)

    assert group.total == 0
    assert group.exit_codes == [2]
    assert group.suite_errors == 1
    assert "suite-level" in (group.error or "")


def test_exit_zero_with_failed_junit_is_failed(tmp_path: Path) -> None:
    """design.md §7.5.4: exit code must not override a reported failure."""
    group = _group(tmp_path, _FAIL, 0)

    assert group.status == "failed"


def test_skipped_cases_are_not_passed(tmp_path: Path) -> None:
    group = _group(tmp_path, _SKIP, 0)

    assert group.skipped == 1
    assert group.status == "error"


def test_declared_node_id_must_be_collected(tmp_path: Path) -> None:
    group = _group(
        tmp_path,
        _PASS,
        0,
        expected_ids={"tests/test_other.py::test_absent"},
    )

    assert group.status == "error"
    assert group.missing == 1


def test_declared_node_id_matches_classname_dialect(tmp_path: Path) -> None:
    """Suite declares a path node-id; pytest may emit a classname node-id."""
    group = _group(
        tmp_path,
        _PASS,
        0,
        expected_ids={"tests/test_x.py::test_a"},
    )

    assert group.status == "passed"
    assert group.missing == 0


def test_canonical_node_id_collapses_both_dialects() -> None:
    assert canonical_node_id("tests/test_x.py::test_a") == canonical_node_id(
        "tests.test_x::test_a"
    )


def test_evaluate_oracle_forwards_declared_ids(tmp_path: Path) -> None:
    spec = OracleSpec(
        f2p=[_CMD],
        expected_ids={"f2p": ["tests/test_x.py::test_absent"]},
    )
    evaluation = evaluate_oracle(spec, tmp_path, tmp_path, runner=_FakeRunner(_PASS))

    assert evaluation.f2p.status == "error"
    assert evaluation.f2p.missing == 1
    assert evaluation.has_error
    assert not evaluation.all_passed


@pytest.mark.parametrize(
    "bad_ids",
    [
        {"f2p": []},
        {"f2p": ["tests/test_x.py"]},
        {"f2p": ["tests/*.py::test_a"]},
        {"hidden": ["hidden/test_hidden.py::test_a"]},
    ],
)
def test_expected_ids_schema_rejects_invalid_declarations(bad_ids: dict) -> None:
    with pytest.raises(ValueError):
        OracleSpec(f2p=[_CMD], expected_ids=bad_ids)


def test_run_task_is_error_when_verifier_collects_nothing(tmp_path: Path) -> None:
    """STATUS.md §6.1: a verifier collecting 0 cases must not be resolved."""
    task = EvalTaskV2(
        id="truth-negative",
        category="edit",
        fixture="fixtures/edit-add-negative",
        message="Fix add().",
        gold_patch="patches/edit-add-negative.patch",
        oracle=OracleSpec(
            f2p=[["python", "-m", "pytest", "-q", "tests/test_add_f2p.py"]],
            expected_ids={
                "f2p": [
                    "tests/test_add_f2p.py::test_add_negatives",
                    "tests/test_add_f2p.py::test_add_mixed_sign",
                ]
            },
        ),
    )
    outcome = asyncio.run(
        run_task(
            task,
            GOLDEN_ROOT / task.fixture,
            FakeProvider(),
            base_dir=GOLDEN_ROOT,
            evidence_dir=tmp_path / "evidence",
            oracle_runner_factory=lambda verification, evidence: _FakeRunner(
                _COLLECT, 2
            ),
        )
    )

    assert outcome.status == "error"
    assert outcome.oracle is not None
    assert outcome.oracle.f2p.total == 0
    assert not outcome.oracle.all_passed
    assert "f2p" in (outcome.error or "")
