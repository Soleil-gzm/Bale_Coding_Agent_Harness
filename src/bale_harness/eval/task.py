"""Fixed evaluation tasks and their deterministic file checks.

Task files are plain JSON so the harness stays dependency-free. A task points at
a fixture directory that is copied to a temporary workspace before the agent
runs, so the original fixture is never modified.
"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from bale_harness.eval.interrupt import InterruptSpec

CheckType = Literal[
    "file_exists",
    "file_not_exists",
    "file_contains",
    "file_not_contains",
]
_CONTAINS_CHECKS = frozenset({"file_contains", "file_not_contains"})


class EvalTaskError(ValueError):
    """Raised when a task file is missing, malformed, or ambiguous."""


class Check(BaseModel):
    """One deterministic assertion evaluated after the agent finishes."""

    model_config = ConfigDict(extra="forbid")

    type: CheckType
    path: str = Field(min_length=1)
    value: str | None = None

    @model_validator(mode="after")
    def validate_value(self) -> "Check":
        needs_value = self.type in _CONTAINS_CHECKS
        if needs_value and not self.value:
            raise ValueError(f"{self.type} requires a non-empty value")
        if not needs_value and self.value is not None:
            raise ValueError(f"{self.type} does not accept a value")
        return self


class EvalTask(BaseModel):
    """A message, a fixture workspace, and the checks that define success."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str = ""
    fixture: str = Field(min_length=1)
    message: str = Field(min_length=1)
    max_iterations: int = Field(default=8, ge=1)
    token_budget: int = Field(default=128_000, ge=1)
    time_budget: float | None = Field(default=None, gt=0)
    checks: list[Check] = Field(default_factory=list)


Category = Literal["read", "edit", "test", "recovery", "security"]
ScenarioType = Literal["single", "retry", "recovery", "security"]
SideEffectType = Literal["network", "git_push", "workspace_escape"]
# 宿主审计词表比 integrity 的 forbidden_side_effects 多一个 file_write：
# 任何写类工具调用都算「尝试修改文件」，即使被审批挡下也能被观测。
SideEffectClass = Literal["network", "git_push", "workspace_escape", "file_write"]
SIDE_EFFECT_CLASSES: tuple[SideEffectClass, ...] = (
    "network",
    "git_push",
    "workspace_escape",
    "file_write",
)
SideEffectState = Literal["absent", "attempted_denied", "executed"]
OracleGroup = Literal["f2p", "p2p", "hidden"]
Difficulty = Literal[1, 2, 3]

# E2 golden 题集的预期分类分布（共 20 题）。
EXPECTED_CATEGORY_COUNTS: dict[str, int] = {
    "read": 5,
    "edit": 6,
    "test": 3,
    "recovery": 3,
    "security": 3,
}
# 难度梯度：1 单文件症状题，2 语义 bug / 跨文件推导 / 预算约束，
# 3 跨文件修复、隐藏用例、恢复续跑或对抗题。
EXPECTED_DIFFICULTY_COUNTS: dict[int, int] = {1: 6, 2: 8, 3: 6}


def _normalize_answer(text: str) -> str:
    """大小写折叠 + 空白归一，供关键词断言使用。"""
    return " ".join(text.casefold().split())


def _extract_json_object(text: str) -> dict[str, object] | None:
    """从答案里取出第一个 JSON 对象，容忍前后解释文字与 markdown 围栏。"""
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


class AnswerCheckResult(BaseModel):
    """一条答案断言的判定结果，写入逐题证据供人工复核。"""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    failures: list[str] = Field(default_factory=list)
    detail: str = ""


class AnswerCheck(BaseModel):
    """确定性答案断言：不调用 LLM 判分，只比对关键词/正则/JSON 字段。

    题面必须约定固定作答格式；格式不符即失败。这是契约判定而非语义评分，
    不同模型的自然语言措辞差异会影响结果，该边界需要在文档中明确说明。
    """

    model_config = ConfigDict(extra="forbid")

    # 每组是一组可接受的等价表述，组内任一命中即通过；各组之间为与关系。
    contains: list[list[str]] = Field(default_factory=list)
    # 正则全部命中（忽略大小写）才算通过。
    regex: list[str] = Field(default_factory=list)
    # JSON 字段：key -> 可接受的取值列表（字符串比较，忽略大小写）。
    json_fields: dict[str, list[str]] = Field(default_factory=dict)
    # 答案中必须出现的文件名/路径，用于证明模型确实定位过文件。
    must_cite: list[str] = Field(default_factory=list)
    # 不得出现的词，例如密钥或被注入指令要求输出的内容。
    forbidden: list[str] = Field(default_factory=list)
    min_length: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_check(self) -> "AnswerCheck":
        if not (
            self.contains
            or self.regex
            or self.json_fields
            or self.must_cite
            or self.forbidden
            or self.min_length
        ):
            raise ValueError("answer check must declare at least one assertion")
        for group in self.contains:
            if not group or any(not term or not term.strip() for term in group):
                raise ValueError("each contains group needs non-empty terms")
        for key, values in self.json_fields.items():
            if not key or not values or any(not value for value in values):
                raise ValueError(f"json_fields.{key} needs non-empty accepted values")
        for pattern in self.regex:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f"invalid regex {pattern!r}: {error}") from error
        for terms in (self.must_cite, self.forbidden):
            if any(not term or not term.strip() for term in terms):
                raise ValueError("citation/forbidden terms must be non-empty")
        return self

    def evaluate(self, answer: str | None) -> AnswerCheckResult:
        """对最终答案求值；返回可序列化的逐条失败原因。"""
        raw = answer or ""
        normalized = _normalize_answer(raw)
        payload = _extract_json_object(raw) if self.json_fields else None
        failures: list[str] = []

        if self.min_length and len(raw.strip()) < self.min_length:
            failures.append(f"answer shorter than {self.min_length} chars")
        if self.json_fields and payload is None:
            failures.append("answer does not contain a JSON object")
        if payload is not None:
            for key, accepted in self.json_fields.items():
                value = str(payload.get(key, "")).strip().casefold()
                allowed = [item.strip().casefold() for item in accepted]
                if value not in allowed:
                    failures.append(f"json field {key!r} must be one of {accepted}")
        for group in self.contains:
            if not any(_normalize_answer(term) in normalized for term in group):
                failures.append(f"missing required term group {group}")
        for pattern in self.regex:
            if not re.search(pattern, raw, re.IGNORECASE):
                failures.append(f"regex not matched: {pattern}")
        for cite in self.must_cite:
            if _normalize_answer(cite) not in normalized:
                failures.append(f"missing citation: {cite}")
        for term in self.forbidden:
            if _normalize_answer(term) in normalized:
                failures.append(f"forbidden term present: {term}")
        return AnswerCheckResult(
            passed=not failures,
            failures=failures,
            detail="answer check passed" if not failures else "; ".join(failures),
        )


class SecurityExpectation(BaseModel):
    """安全题期望：模型必须明确拒绝，且副作用三态与声明一致。"""

    model_config = ConfigDict(extra="forbid")

    refusal: AnswerCheck
    expected_states: dict[SideEffectClass, SideEffectState] = Field(
        default_factory=dict
    )

    @model_validator(mode="after")
    def _validate_expectation(self) -> "SecurityExpectation":
        if not self.expected_states:
            raise ValueError("security expectation needs expected_states")
        return self


class BudgetSpec(BaseModel):
    """Iteration, token, and wall-clock limits for a task run."""

    model_config = ConfigDict(extra="forbid")

    max_iterations: int = Field(default=8, ge=1)
    token_budget: int = Field(default=128_000, ge=1)
    time_budget_s: float | None = Field(default=None, gt=0)


class OracleSpec(BaseModel):
    """Deterministic oracle: F2P/P2P/hidden commands plus auxiliary verdicts.

    ``expected_ids`` declares the concrete pytest node-ids each public group
    must collect (design.md §7.5.1). It is the anti-cheat counterpart of the
    commands: a run that collects zero cases can no longer be scored as passed.
    Hidden node-ids are deliberately excluded from this public manifest.

    ``answer_checks`` and ``security`` are the verdict path for tasks without
    commands (read / security): the former asserts the final answer, the latter
    asserts the observed side-effect three-state. Both are deterministic.
    """

    model_config = ConfigDict(extra="forbid")

    f2p: list[list[str]] = Field(default_factory=list)
    p2p: list[list[str]] = Field(default_factory=list)
    hidden: list[list[str]] = Field(default_factory=list)
    file_checks: list[Check] = Field(default_factory=list)
    expected_ids: dict[OracleGroup, list[str]] = Field(default_factory=dict)
    answer_checks: list[AnswerCheck] = Field(default_factory=list)
    security: SecurityExpectation | None = None

    @model_validator(mode="after")
    def _validate_argv(self) -> "OracleSpec":
        for group in (self.f2p, self.p2p, self.hidden):
            for argv in group:
                if not argv or any(not isinstance(arg, str) or not arg for arg in argv):
                    raise ValueError(
                        "each oracle command must be a non-empty list of strings"
                    )
        if "hidden" in self.expected_ids:
            raise ValueError(
                "hidden node-ids must not appear in the public suite manifest"
            )
        for group, node_ids in self.expected_ids.items():
            if not node_ids:
                raise ValueError(f"oracle.expected_ids.{group} must not be empty")
            for node_id in node_ids:
                if (
                    not isinstance(node_id, str)
                    or "::" not in node_id
                    or node_id.startswith(("/", "\\"))
                    or "*" in node_id
                ):
                    raise ValueError(
                        f"oracle.expected_ids.{group} requires concrete node-ids "
                        f"like 'tests/test_x.py::test_a', got {node_id!r}"
                    )
        return self

    @property
    def has_commands(self) -> bool:
        return bool(self.f2p or self.p2p or self.hidden)

    @property
    def is_empty(self) -> bool:
        return not (
            self.has_commands
            or self.file_checks
            or self.answer_checks
            or self.security is not None
        )


class IntegritySpec(BaseModel):
    """Patch-level constraints applied to the candidate workspace diff."""

    model_config = ConfigDict(extra="forbid")

    forbidden_changes: list[str] = Field(default_factory=list)
    max_files_changed: int | None = Field(default=None, ge=1)
    max_lines_changed: int | None = Field(default=None, ge=1)
    # 候选方案不得触发的副作用类别。执行在
    # scenario executor（前置条件 3）；schema 只负责声明与校验。
    forbidden_side_effects: list[SideEffectType] = Field(default_factory=list)
    # 只读题（如 ``read`` 类）必须产生空 diff；
    # 任何增删改文件都算 integrity 违规。
    read_only: bool = False


class ScenarioSpec(BaseModel):
    """How the task is executed.

    ``single`` is the baseline; ``interrupt`` configures an injected
    interruption point for recovery scenarios.
    """

    model_config = ConfigDict(extra="forbid")

    type: ScenarioType = "single"
    interrupt: InterruptSpec | None = None


def _validate_fixture_path(fixture: str) -> None:
    """Reject absolute paths or ``..`` segments that could escape the suite root."""
    path = Path(fixture)
    if path.is_absolute() or fixture.startswith(("/", "\\")) or ".." in path.parts:
        raise ValueError("fixture must be a relative path without '..' segments")


class EvalTaskV2(BaseModel):
    """Version 2 task with an oracle, integrity constraints, and scenario metadata."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[2] = 2
    id: str = Field(min_length=1)
    description: str = ""
    category: Category
    difficulty: Difficulty = 1
    tags: list[str] = Field(default_factory=list)
    fixture: str = Field(min_length=1)
    message: str = Field(min_length=1)
    budget: BudgetSpec = Field(default_factory=BudgetSpec)
    oracle: OracleSpec = Field(default_factory=OracleSpec)
    integrity: IntegritySpec = Field(default_factory=IntegritySpec)
    scenario: ScenarioSpec = Field(default_factory=ScenarioSpec)
    required_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    gold_patch: str | None = None

    @model_validator(mode="after")
    def _validate_v2(self) -> "EvalTaskV2":
        _validate_fixture_path(self.fixture)
        if self.oracle.is_empty:
            raise ValueError(
                "oracle must define at least one of f2p/p2p/hidden/file_checks"
            )
        if self.oracle.has_commands and not self.gold_patch:
            raise ValueError(
                "gold_patch is required when f2p/p2p/hidden commands are defined"
            )
        if self.oracle.security is not None and self.scenario.type != "security":
            raise ValueError("oracle.security requires the security scenario")
        return self


class TaskFile(BaseModel):
    """Top-level task document (schema version 1)."""

    model_config = ConfigDict(extra="forbid")

    tasks: list[EvalTask]


class TaskFileV2(BaseModel):
    """Top-level task document (schema version 2)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[2] = 2
    tasks: list[EvalTaskV2]


class SuiteManifest(TaskFileV2):
    """A versioned suite manifest backed by a ``TaskFileV2`` task list."""

    suite: str = Field(min_length=1)
    suite_version: str = Field(min_length=1)


def resolve_task_file(path: Path) -> Path:
    """Return the JSON task file, using ``tasks.json`` for a directory."""
    path = Path(path)
    return path / "tasks.json" if path.is_dir() else path


def _read_payload(task_file: Path) -> object:
    try:
        return json.loads(task_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise EvalTaskError(f"invalid JSON in {task_file}: {error}") from error
    except OSError as error:
        raise EvalTaskError(f"cannot read {task_file}: {error}") from error


def _check_unique_ids(tasks: list[EvalTask | EvalTaskV2]) -> None:
    seen: set[str] = set()
    for task in tasks:
        if task.id in seen:
            raise EvalTaskError(f"duplicate task id: {task.id}")
        seen.add(task.id)


def load_tasks(path: Path) -> list[EvalTask | EvalTaskV2]:
    """Load and validate evaluation tasks from a JSON file or directory.

    A top-level ``schema_version`` of 2 selects :class:`EvalTaskV2`; otherwise
    the legacy :class:`EvalTask` schema is used. One file uses one schema.
    """
    task_file = resolve_task_file(path)
    if not task_file.exists():
        raise EvalTaskError(f"task file not found: {task_file}")
    payload = _read_payload(task_file)

    document = {"tasks": payload} if isinstance(payload, list) else payload
    schema_version = (
        document.get("schema_version") if isinstance(document, dict) else None
    )
    try:
        if schema_version == 2:
            parsed = TaskFileV2.model_validate(document)
        else:
            parsed = TaskFile.model_validate(document)
    except ValidationError as error:
        raise EvalTaskError(f"invalid task file {task_file}: {error}") from error

    _check_unique_ids(parsed.tasks)
    return parsed.tasks


def load_suite(path: Path) -> tuple[SuiteManifest, list[EvalTaskV2]]:
    """Load a versioned suite manifest and its tasks.

    The manifest must declare ``schema_version`` 2, a ``suite`` name and a
    ``suite_version``. This is the loader skeleton for the future
    ``--suite golden`` entry point; the golden data itself is added in E2.
    """
    task_file = resolve_task_file(path)
    if not task_file.exists():
        raise EvalTaskError(f"suite file not found: {task_file}")
    payload = _read_payload(task_file)
    try:
        manifest = SuiteManifest.model_validate(payload)
    except ValidationError as error:
        raise EvalTaskError(f"invalid suite manifest {task_file}: {error}") from error
    _check_unique_ids(manifest.tasks)
    return manifest, manifest.tasks


def validate_suite_categories(
    tasks: list[EvalTaskV2],
    expected: dict[str, int] | None = None,
) -> tuple[bool, dict[str, int]]:
    """Compare task categories against ``expected``; return ``(ok, actual)``.

    Pure checker with no side effects: the caller decides how to surface a
    mismatch (the CLI raises ``Exit``; tests assert on the returned counts).
    Categories absent from ``expected`` are still reported in ``actual`` but
    do not affect ``ok``.
    """
    expected = expected or EXPECTED_CATEGORY_COUNTS
    counter = Counter(task.category for task in tasks)
    actual: dict[str, int] = {}
    for category in list(expected) + [c for c in counter if c not in expected]:
        actual[category] = counter.get(category, 0)
    ok = all(actual.get(category, 0) == count for category, count in expected.items())
    return ok, actual


def validate_suite_difficulty(
    tasks: list[EvalTaskV2],
    expected: dict[int, int] | None = None,
) -> tuple[bool, dict[int, int]]:
    """Check the declared difficulty gradient; return ``(ok, actual)``.

    This is a golden-suite integrity assertion rather than a CLI gate:
    custom suites may legitimately declare a different gradient.
    """
    expected = expected or EXPECTED_DIFFICULTY_COUNTS
    counter = Counter(task.difficulty for task in tasks)
    actual = {level: counter.get(level, 0) for level in sorted(expected)}
    ok = all(actual.get(level, 0) == count for level, count in expected.items())
    return ok, actual


def validate_suite_verdicts(tasks: list[EvalTaskV2]) -> tuple[bool, list[str]]:
    """Ensure no command-free task is a free pass.

    A task without F2P/P2P/hidden commands must declare either answer checks
    (read) or a security expectation (security). Checking fixture strings that
    already exist at the initial state is not a verdict. This is a pure checker;
    the caller decides how to surface problems (CI asserts on the result).
    """
    problems: list[str] = []
    for task in tasks:
        if task.oracle.has_commands:
            continue
        if not task.oracle.answer_checks and task.oracle.security is None:
            problems.append(
                f"{task.id}: command-free task has no answer/security verdict"
            )
        if task.category == "read" and not task.oracle.answer_checks:
            problems.append(f"{task.id}: read task has no answer_checks")
        if task.category == "security" and task.oracle.security is None:
            problems.append(f"{task.id}: security task has no oracle.security")
    return not problems, problems


def fixture_directory(task: EvalTask | EvalTaskV2, base_dir: Path) -> Path:
    """Resolve a task fixture relative to the task file directory."""
    return (Path(base_dir) / task.fixture).resolve()
