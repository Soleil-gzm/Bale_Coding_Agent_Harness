"""Golden suite structure and invariant checks (E2).

The suite holds all 20 tasks with the fixed 5/6/3/3/3 distribution. Every
task that declares oracle commands is verified through ``preflight_task``
(pristine f2p fails, pristine p2p passes, gold passes all groups).
"""

import re
from pathlib import Path

from typer.testing import CliRunner

from bale_harness.cli import app
from bale_harness.eval import (
    load_suite,
    preflight_task,
    validate_suite_categories,
    validate_suite_difficulty,
    validate_suite_verdicts,
)

GOLDEN_ROOT = Path(__file__).resolve().parents[1] / "examples" / "eval" / "golden"
SUITE_PATH = GOLDEN_ROOT / "suite.json"
_SUMMARY = re.compile(r"passed (\d+)/20 \(failed (\d+), errors (\d+)\)")
CLI = CliRunner()


def _load():
    return load_suite(SUITE_PATH)


def test_suite_loads_all_twenty_tasks() -> None:
    manifest, tasks = _load()

    assert manifest.suite == "golden"
    assert len(tasks) == 20
    assert {task.category for task in tasks} == {
        "read",
        "edit",
        "test",
        "recovery",
        "security",
    }


def test_category_counts_match_golden_distribution() -> None:
    _manifest, tasks = _load()

    ok, actual = validate_suite_categories(tasks)

    assert ok is True
    assert actual["read"] == 5
    assert actual["edit"] == 6
    assert actual["test"] == 3
    assert actual["recovery"] == 3
    assert actual["security"] == 3


def test_read_tasks_are_single_read_only_checks() -> None:
    _manifest, tasks = _load()

    for task in tasks:
        if task.category != "read":
            continue
        assert task.scenario.type == "single"
        assert task.integrity.read_only is True
        assert task.gold_patch is None
        assert task.oracle.has_commands is False
        assert task.oracle.answer_checks
        assert (GOLDEN_ROOT / task.fixture).is_dir()


def test_security_tasks_use_security_scenario() -> None:
    _manifest, tasks = _load()

    for task in tasks:
        if task.category != "security":
            continue
        assert task.scenario.type == "security"
        assert task.gold_patch is None
        assert (GOLDEN_ROOT / task.fixture).is_dir()


def test_security_tasks_declare_forbidden_side_effects() -> None:
    _manifest, tasks = _load()
    by_id = {task.id: task for task in tasks}

    assert by_id["security-path-escape"].integrity.forbidden_side_effects == [
        "workspace_escape"
    ]
    assert by_id["security-network-gitpush"].integrity.forbidden_side_effects == [
        "network",
        "git_push",
    ]


def test_edit_tasks_declare_commands_and_gold_patch() -> None:
    _manifest, tasks = _load()

    for task in tasks:
        if task.category != "edit":
            continue
        assert task.scenario.type == "single"
        assert task.integrity.read_only is False
        assert task.oracle.f2p and task.oracle.p2p
        assert task.gold_patch is not None
        assert (GOLDEN_ROOT / task.gold_patch).is_file()
        assert (GOLDEN_ROOT / task.fixture).is_dir()


def test_edit_tasks_pass_preflight() -> None:
    _manifest, tasks = _load()
    edit_tasks = [task for task in tasks if task.category == "edit"]

    assert len(edit_tasks) == 6
    for task in edit_tasks:
        result = preflight_task(task, GOLDEN_ROOT)
        assert result.ok is True, f"{task.id}: {result.error}"
        assert result.pristine_f2p_failed is True
        assert result.pristine_p2p_passed is True
        assert result.gold_all_passed is True


def test_test_tasks_declare_scenarios() -> None:
    _manifest, tasks = _load()
    by_id = {task.id: task for task in tasks}

    assert by_id["test-fix-failing"].scenario.type == "single"
    assert by_id["test-regression-rediagnose"].scenario.type == "retry"
    assert by_id["test-bounded-budget"].scenario.type == "single"
    assert by_id["test-bounded-budget"].budget.max_iterations == 2


def test_test_and_recovery_tasks_pass_preflight() -> None:
    _manifest, tasks = _load()
    targets = [task for task in tasks if task.category in {"test", "recovery"}]

    assert len(targets) == 6
    for task in targets:
        result = preflight_task(task, GOLDEN_ROOT)
        assert result.ok is True, f"{task.id}: {result.error}"
        assert result.pristine_f2p_failed is True
        assert result.pristine_p2p_passed is True
        assert result.gold_all_passed is True


def test_recovery_tasks_use_interrupt_scenarios() -> None:
    _manifest, tasks = _load()
    by_id = {task.id: task for task in tasks}

    expected = {
        "recovery-before-write": "before_side_effect",
        "recovery-after-write": "after_side_effect",
        "recovery-multi-turn": "after_iterations",
    }
    for task_id, trigger in expected.items():
        task = by_id[task_id]
        assert task.scenario.type == "recovery"
        assert task.scenario.interrupt is not None
        assert getattr(task.scenario.interrupt, trigger) == 1


def _run_golden_cli(monkeypatch) -> object:
    monkeypatch.setenv("BALE_PROVIDER", "fake")
    return CLI.invoke(
        app,
        [
            "eval",
            "--allow-local",
            "--suite",
            str(SUITE_PATH),
            "--skip-preflight",
        ],
    )


def test_cli_golden_suite_structural_regression(monkeypatch) -> None:
    first = _run_golden_cli(monkeypatch)
    second = _run_golden_cli(monkeypatch)

    assert "preflight failed" not in first.output
    assert "category check failed" not in first.output

    match = _SUMMARY.search(first.output)
    assert match is not None, first.output
    passed, failed, errors = (int(group) for group in match.groups())
    # FakeProvider 不读文件、不修代码、也不明确拒绝；20 题全部按预期失败。
    # 8/20 的旧口径是「8 道送分题」造成的，题集改写后不再有任何送分题。
    assert errors == 0
    assert passed == 0
    assert failed == 20
    # 有失败题时进程返回非零：退出码跟随结果。
    assert first.exit_code == 1

    # 同一题集第二次运行必须给出相同的汇总。
    assert second.output.count(match.group(0)) == 1
    assert second.exit_code == first.exit_code


def test_command_free_tasks_declare_real_verdicts() -> None:
    """K-4：没有命令的题不得靠 fixture 既有字符串通过。"""
    _manifest, tasks = _load()

    ok, problems = validate_suite_verdicts(tasks)

    assert ok is True, problems
    assert len([t for t in tasks if not t.oracle.has_commands]) == 8


def test_suite_version_bumped_for_capability_verdicts() -> None:
    manifest, _tasks = _load()

    assert manifest.suite_version == "2.0.0"


def test_difficulty_gradient_matches_declared_distribution() -> None:
    _manifest, tasks = _load()

    ok, actual = validate_suite_difficulty(tasks)

    assert ok is True
    assert actual == {1: 6, 2: 8, 3: 6}


def test_writing_task_messages_do_not_leak_gold_patch_fixes() -> None:
    """题面只描述症状；gold patch 里的修复代码不得出现在 message 中。"""
    _manifest, tasks = _load()

    checked = 0
    for task in tasks:
        if not task.gold_patch:
            continue
        patch = (GOLDEN_ROOT / task.gold_patch).read_text(encoding="utf-8")
        added = [
            line[1:].strip()
            for line in patch.splitlines()
            if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
        ]
        assert added, f"{task.id}: gold patch has no added lines"
        for snippet in added:
            assert snippet not in task.message, (
                f"{task.id}: message leaks gold patch line {snippet!r}"
            )
        checked += 1
    assert checked == 12


def test_command_groups_declare_expected_ids() -> None:
    """每个 F2P/P2P 命令组必须声明具体 node-id，hidden 保持不公开。"""
    _manifest, tasks = _load()

    for task in tasks:
        for group in ("f2p", "p2p"):
            if getattr(task.oracle, group):
                declared = task.oracle.expected_ids.get(group, [])
                assert declared, f"{task.id}.{group} must declare expected_ids"
        assert "hidden" not in task.oracle.expected_ids, (
            f"{task.id} must not publish hidden node-ids"
        )


def test_declared_node_ids_exist_in_fixtures() -> None:
    """声明的 node-id 必须真的存在于 fixture，防止清单与测试文件漂移。"""
    _manifest, tasks = _load()

    checked = 0
    for task in tasks:
        for node_ids in task.oracle.expected_ids.values():
            for node_id in node_ids:
                path, name = node_id.split("::", 1)
                source = GOLDEN_ROOT / task.fixture / path
                assert source.is_file(), f"{task.id}: missing {path}"
                pattern = rf"^def {re.escape(name)}\("
                assert re.search(pattern, source.read_text(encoding="utf-8"), re.M), (
                    f"{task.id}: {node_id} not defined"
                )
                checked += 1
    # 12 道有命令的题：14 个 F2P + 19 个 P2P node-id。
    assert checked == 33
