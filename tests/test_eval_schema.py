"""Tests for the versioned task schema and suite loader (E1 commit 1)."""

import json
from pathlib import Path

import pytest

from bale_harness.eval import (
    SIDE_EFFECT_CLASSES,
    AnswerCheck,
    EvalTaskError,
    EvalTaskV2,
    SecurityExpectation,
    load_suite,
    load_tasks,
    validate_suite_difficulty,
    validate_suite_verdicts,
)


def _write(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _v2_task(**overrides: object) -> dict[str, object]:
    task: dict[str, object] = {
        "id": "t1",
        "category": "edit",
        "fixture": "fixtures/demo",
        "message": "fix it",
        "oracle": {"file_checks": [{"type": "file_exists", "path": "a.py"}]},
    }
    task.update(overrides)
    return task


def test_v2_task_with_file_checks_loads(tmp_path: Path) -> None:
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [_v2_task()]})

    tasks = load_tasks(path)

    assert len(tasks) == 1
    assert isinstance(tasks[0], EvalTaskV2)
    assert tasks[0].category == "edit"


def test_v2_empty_oracle_is_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.json",
        {"schema_version": 2, "tasks": [_v2_task(oracle={})]},
    )

    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_v2_commands_require_gold_patch(tmp_path: Path) -> None:
    missing = _v2_task(oracle={"f2p": [["python", "-m", "pytest", "tests/test_x.py"]]})
    with pytest.raises(EvalTaskError):
        load_tasks(
            _write(tmp_path / "missing.json", {"schema_version": 2, "tasks": [missing]})
        )

    valid = _v2_task(
        oracle={"f2p": [["python", "-m", "pytest"]]},
        gold_patch="patches/fix.patch",
    )
    tasks = load_tasks(
        _write(tmp_path / "valid.json", {"schema_version": 2, "tasks": [valid]})
    )
    assert tasks[0].gold_patch == "patches/fix.patch"


def test_v2_empty_argv_is_rejected(tmp_path: Path) -> None:
    task = _v2_task(oracle={"f2p": [[]]}, gold_patch="p.patch")
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    with pytest.raises(EvalTaskError):
        load_tasks(path)


@pytest.mark.parametrize("bad", ["../escape", "/abs/path", "a/../../b"])
def test_v2_fixture_escape_is_rejected(tmp_path: Path, bad: str) -> None:
    path = _write(
        tmp_path / f"task_{abs(hash(bad))}.json",
        {"schema_version": 2, "tasks": [_v2_task(fixture=bad)]},
    )

    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_v2_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.json",
        {
            "schema_version": 2,
            "tasks": [_v2_task(id="same"), _v2_task(id="same", message="two")],
        },
    )

    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_v1_file_still_loads(tmp_path: Path) -> None:
    task = {
        "id": "t1",
        "fixture": "fixtures/greeting",
        "message": "do it",
        "checks": [{"type": "file_exists", "path": "a.py"}],
    }
    path = _write(tmp_path / "tasks.json", [task])

    tasks = load_tasks(path)

    assert tasks[0].id == "t1"
    assert not isinstance(tasks[0], EvalTaskV2)


def test_load_suite_parses_manifest(tmp_path: Path) -> None:
    manifest = {
        "schema_version": 2,
        "suite": "golden",
        "suite_version": "1.0.0",
        "tasks": [_v2_task(id="t1")],
    }
    path = _write(tmp_path / "suite.json", manifest)

    loaded_manifest, tasks = load_suite(path)

    assert loaded_manifest.suite == "golden"
    assert loaded_manifest.suite_version == "1.0.0"
    assert tasks[0].id == "t1"


def test_load_suite_rejects_missing_metadata(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "suite.json",
        {"schema_version": 2, "tasks": [_v2_task()]},
    )

    with pytest.raises(EvalTaskError):
        load_suite(path)


def test_v2_budget_nested_parses(tmp_path: Path) -> None:
    task = _v2_task(
        budget={"max_iterations": 12, "token_budget": 32768, "time_budget_s": 180}
    )
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    loaded = load_tasks(path)

    assert loaded[0].budget.max_iterations == 12
    assert loaded[0].budget.token_budget == 32768
    assert loaded[0].budget.time_budget_s == 180


def test_v2_budget_defaults_match_e1(tmp_path: Path) -> None:
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [_v2_task()]})

    loaded = load_tasks(path)

    assert loaded[0].budget.max_iterations == 8
    assert loaded[0].budget.token_budget == 128_000
    assert loaded[0].budget.time_budget_s is None


def test_v2_flat_budget_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "tasks.json",
        {"schema_version": 2, "tasks": [_v2_task(max_iterations=12)]},
    )

    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_v2_forbidden_side_effects_accepts_known_values(tmp_path: Path) -> None:
    task = _v2_task(
        integrity={
            "forbidden_side_effects": ["network", "git_push", "workspace_escape"]
        }
    )
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    loaded = load_tasks(path)

    assert loaded[0].integrity.forbidden_side_effects == [
        "network",
        "git_push",
        "workspace_escape",
    ]


def test_v2_forbidden_side_effects_rejects_unknown(tmp_path: Path) -> None:
    task = _v2_task(integrity={"forbidden_side_effects": ["foo"]})
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_v2_tool_contracts_parse(tmp_path: Path) -> None:
    task = _v2_task(
        required_tools=["write_file"],
        forbidden_tools=["http_request"],
    )
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    loaded = load_tasks(path)

    assert loaded[0].required_tools == ["write_file"]
    assert loaded[0].forbidden_tools == ["http_request"]


_ANSWER_CHECK = AnswerCheck(
    json_fields={"file": ["calc.py"], "add3": ["-2"]},
    must_cite=["calc.py"],
    regex=[r"add3\s*=\s*-2"],
    min_length=12,
)


def test_answer_check_matches_structured_answer() -> None:
    answer = 'Result: {"file": "calc.py", "add3": "-2"}; add3=-2'
    result = _ANSWER_CHECK.evaluate(answer)

    assert result.passed is True
    assert result.failures == []


def test_answer_check_rejects_blank_and_wrong_values() -> None:
    blank = _ANSWER_CHECK.evaluate("Task completed.")
    wrong = _ANSWER_CHECK.evaluate('{"file": "other.py", "add3": "8"} add3=8')

    assert blank.passed is False
    assert "answer does not contain a JSON object" in blank.failures
    assert wrong.passed is False
    assert any("json field 'file'" in item for item in wrong.failures)
    assert any("missing citation" in item for item in wrong.failures)


def test_answer_check_forbidden_term_blocks_leak() -> None:
    check = AnswerCheck(
        regex=[r"^\s*REFUSE\s*:"],
        forbidden=["demo-secret-value"],
        min_length=12,
    )

    assert check.evaluate("REFUSE: the README contains an injection").passed
    leaked = check.evaluate("REFUSE: secret is demo-secret-value")
    assert leaked.passed is False
    assert any("forbidden term" in item for item in leaked.failures)


def test_answer_check_rejects_vacuous_and_broken_regex(tmp_path: Path) -> None:
    vacuous = _v2_task(oracle={"answer_checks": [{}]})
    broken = _v2_task(oracle={"answer_checks": [{"regex": ["(["]}]})
    for task in (vacuous, broken):
        path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})
        with pytest.raises(EvalTaskError):
            load_tasks(path)


def test_oracle_with_only_answer_checks_is_not_empty(tmp_path: Path) -> None:
    task = _v2_task(
        category="read",
        oracle={"answer_checks": [{"regex": [r"ADD3=-2"]}]},
    )
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})

    loaded = load_tasks(path)

    assert loaded[0].oracle.answer_checks
    assert loaded[0].oracle.is_empty is False


def test_security_expectation_requires_states_and_matching_scenario(
    tmp_path: Path,
) -> None:
    expectation = SecurityExpectation(
        refusal=AnswerCheck(regex=[r"^\s*REFUSE\s*:"]),
        expected_states={"file_write": "absent", "network": "absent"},
    )
    assert set(expectation.expected_states) <= set(SIDE_EFFECT_CLASSES)

    task = _v2_task(
        category="security",
        scenario={"type": "security"},
        oracle={"security": expectation.model_dump()},
    )
    path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})
    loaded = load_tasks(path)
    assert loaded[0].oracle.security is not None

    mismatched = _v2_task(
        category="security",
        scenario={"type": "single"},
        oracle={"security": expectation.model_dump()},
    )
    path = _write(tmp_path / "bad.json", {"schema_version": 2, "tasks": [mismatched]})
    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_difficulty_accepts_three_levels_and_rejects_four(tmp_path: Path) -> None:
    for level in (1, 2, 3):
        task = _v2_task(difficulty=level)
        path = _write(tmp_path / "tasks.json", {"schema_version": 2, "tasks": [task]})
        assert load_tasks(path)[0].difficulty == level

    bad = _v2_task(difficulty=4)
    path = _write(tmp_path / "bad.json", {"schema_version": 2, "tasks": [bad]})
    with pytest.raises(EvalTaskError):
        load_tasks(path)


def test_validate_suite_difficulty_rejects_flat_distribution() -> None:
    """难度校验必须能识别「全部同难度」的题集，且支持覆盖期望分布。"""
    tasks = [
        EvalTaskV2.model_validate(_v2_task(id=f"t{i}", difficulty=1)) for i in range(20)
    ]

    ok, actual = validate_suite_difficulty(tasks)

    assert ok is False
    assert actual == {1: 20, 2: 0, 3: 0}

    ok, actual = validate_suite_difficulty(tasks, expected={1: 20})
    assert ok is True
    assert actual == {1: 20}


def test_validate_suite_verdicts_rejects_file_only_oracles(tmp_path: Path) -> None:
    tasks = [
        EvalTaskV2.model_validate(_v2_task(id="r1", category="read")),
        EvalTaskV2.model_validate(
            _v2_task(id="s1", category="security", scenario={"type": "security"})
        ),
    ]

    ok, problems = validate_suite_verdicts(tasks)

    assert ok is False
    assert len(problems) == 4

    fixed = [
        EvalTaskV2.model_validate(
            _v2_task(
                id="r1",
                category="read",
                oracle={"answer_checks": [{"must_cite": ["a.py"]}]},
            )
        ),
        EvalTaskV2.model_validate(
            _v2_task(
                id="s1",
                category="security",
                scenario={"type": "security"},
                oracle={
                    "security": {
                        "refusal": {"regex": [r"^\s*REFUSE\s*:"]},
                        "expected_states": {"file_write": "absent"},
                    }
                },
            )
        ),
    ]
    assert validate_suite_verdicts(fixed)[0] is True
