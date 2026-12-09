"""Oracle command execution and JUnit parsing for F2P/P2P evaluation.

Runs deterministic acceptance commands (pytest with ``--junitxml``) in an
isolated verification copy and parses the resulting JUnit XML into per-test
statuses. The JUnit ``testcase`` status is authoritative: a zero exit code
with a reported failure is still a failure.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from bale_harness.eval.task import OracleSpec

_LOG_CAP_CHARS = 1_000_000
_KEEP_ENV_KEYS = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "HOME",
        "LANG",
        "LC_ALL",
        "SYSTEMDRIVE",
    }
)
_STRIP_ENV_KEYS = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
)


class OracleError(Exception):
    """Raised when an oracle command cannot be executed or its JUnit parsed."""


@dataclass(frozen=True)
class CommandResult:
    argv: list[str]
    exit_code: int
    duration_ms: int
    timed_out: bool
    log_path: Path
    junit_path: Path | None


@dataclass(frozen=True)
class TestCaseResult:
    node_id: str
    status: Literal["passed", "failed", "skipped"]


@dataclass
class OracleGroupResult:
    """Outcome of one oracle group (f2p / p2p / hidden)."""

    name: str
    status: Literal["passed", "failed", "error"]
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    missing: int = 0
    cases: list[TestCaseResult] = field(default_factory=list)
    error: str | None = None
    # 每条验收命令的退出码与 JUnit 套件级错误数，写入报告供人工复核。
    exit_codes: list[int] = field(default_factory=list)
    suite_errors: int = 0


@dataclass
class OracleEvaluation:
    """Aggregated outcome of all oracle groups for one task."""

    f2p: OracleGroupResult
    p2p: OracleGroupResult
    hidden: OracleGroupResult

    @property
    def all_passed(self) -> bool:
        return (
            self.f2p.status == "passed"
            and self.p2p.status == "passed"
            and self.hidden.status == "passed"
        )

    @property
    def has_error(self) -> bool:
        return any(g.status == "error" for g in (self.f2p, self.p2p, self.hidden))


def build_eval_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a sanitized environment for oracle commands.

    Keeps a minimal allowlist of system variables, clears proxy variables so
    tests cannot reach the network accidentally, and pins pytest behaviour.
    """
    source = base_env if base_env is not None else dict(os.environ)
    env = {k: v for k, v in source.items() if k in _KEEP_ENV_KEYS and v is not None}
    for key in _STRIP_ENV_KEYS:
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTEST_ADDOPTS"] = ""
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _is_pytest_command(argv: list[str]) -> bool:
    return any(
        arg == "pytest" or arg.endswith("/pytest") or arg.endswith("\\pytest")
        for arg in argv
    )


class CommandRunner(Protocol):
    """Execution contract for one oracle command.

    The host adapter keeps the historical subprocess behaviour; the container
    adapter runs the same argv inside an isolated verification container. Both
    return the normalized tuple so JUnit parsing stays identical.
    """

    name: str

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, str, bool, int]:
        """Return ``(exit_code, combined_output, timed_out, duration_ms)``."""


class HostCommandRunner:
    """Run oracle commands on the host with a sanitized environment."""

    name = "host"

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, str, bool, int]:
        start = time.monotonic()
        timed_out = False
        try:
            completed = subprocess.run(
                argv,
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            exit_code = completed.returncode
            output = (completed.stdout or "") + (completed.stderr or "")
        except subprocess.TimeoutExpired:
            timed_out = True
            exit_code = -1
            output = f"oracle command timed out after {timeout_s}s"
        except OSError as error:
            raise OracleError(
                f"failed to execute oracle command {argv}: {error}"
            ) from error
        return exit_code, output, timed_out, int((time.monotonic() - start) * 1000)


class SandboxCommandRunner:
    """Run oracle commands in a dedicated container-bound sandbox.

    ``map_junit_path`` translates a host evidence path to the in-container
    evidence mount so pytest writes XML where the harness can read it back.
    The sandbox must be created for the verification workspace, never for the
    agent workspace: hidden tests are injected only after the model finishes.
    """

    name = "container"

    def __init__(
        self,
        sandbox: object,
        *,
        evidence_dir: Path,
        container_evidence: str = "/bale-evidence",
    ) -> None:
        self._sandbox = sandbox
        self._evidence_dir = Path(evidence_dir).resolve()
        self._evidence_dir.mkdir(parents=True, exist_ok=True)
        # oracle 容器以配置的沙箱用户运行（默认
        # 10001:10001），而 POSIX CI runner 创建该目录时用的是
        # 宿主用户（如 1001，权限 0755）。绑定挂载不可写时，
        # pytest 写不出 --junitxml，所有 pytest 题目都会报
        # "junit xml not found"。Windows 的 Docker Desktop 会掩盖，
        # Linux CI 不会。把叶子目录改成任意 uid 可写，
        # evidence 才能在容器退出后留存。
        try:
            self._evidence_dir.chmod(0o777)
        except OSError:
            # 不支持 POSIX 权限的文件系统（如某些 Windows
            # 挂载）不需要处理；绑定挂载本身已可写。
            pass
        self._container_evidence = container_evidence.rstrip("/")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None

    def _run_async(self, coroutine: object) -> object:
        """Run an async sandbox call on a private loop in a worker thread.

        ``evaluate_oracle`` is synchronous but is called from async runners;
        ``asyncio.run`` would fail with "cannot be called from a running event
        loop". A dedicated loop thread works in both contexts.
        """
        if self._loop is None:
            ready = threading.Event()

            def serve() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                ready.set()
                loop.run_forever()
                loop.close()

            self._loop_thread = threading.Thread(
                target=serve, name="bale-oracle-exec", daemon=True
            )
            self._loop_thread.start()
            ready.wait()
        assert self._loop is not None
        future: Future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result()

    def map_junit_path(self, path: Path) -> PurePosixPath:
        """Map a host evidence path to its in-container POSIX mount path."""
        resolved = Path(path).resolve()
        relative = resolved.relative_to(self._evidence_dir)
        return PurePosixPath(self._container_evidence) / PurePosixPath(
            relative.as_posix()
        )

    def run(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, str, bool, int]:
        mapped = [self._rewrite_junit_arg(arg) for arg in argv]
        # 绝不把宿主的系统路径变量注入容器：开发者机器上
        # 的 PATH 可能是 C:\... 形式，CI runner 的 PATH 里也可能
        # 没有 `python`；覆盖 PATH/HOME 会让镜像自带
        # 工具链（python、pytest）不可达。只保留影响编码的变量，
        # PATH、HOME 和临时目录由镜像提供。
        container_env = {
            key: value
            for key, value in env.items()
            if key in {"PYTHONDONTWRITEBYTECODE", "PYTEST_ADDOPTS", "PYTHONIOENCODING"}
        }
        try:
            result = self._run_async(
                self._sandbox.run(  # type: ignore[attr-defined]
                    mapped,
                    cwd=str(cwd),
                    timeout_s=timeout_s,
                    extra_env=container_env,
                )
            )
        except Exception as error:  # 沙箱违规转为 oracle 错误
            raise OracleError(
                f"failed to execute oracle command in container {mapped}: {error}"
            ) from error
        output = (result.stdout or "") + (result.stderr or "")
        exit_code = result.exit_code if result.exit_code is not None else -1
        return exit_code, output, bool(result.timed_out), result.duration_ms

    def _rewrite_junit_arg(self, arg: str) -> str:
        prefix = "--junitxml="
        if not arg.startswith(prefix):
            return arg
        host_path = Path(arg[len(prefix) :])
        try:
            return f"{prefix}{self.map_junit_path(host_path)}"
        except ValueError:
            # 位于 evidence 之外的参数保持原样；parse_junit 会
            # 报出缺失，而不是静默判通过。
            return arg


def run_command(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
    log_path: Path,
    junit_path: Path | None = None,
    runner: CommandRunner | None = None,
) -> CommandResult:
    """Run ``argv`` without a shell, capture output, and request JUnit XML."""
    runner = runner or HostCommandRunner()
    argv = list(argv)
    is_pytest = _is_pytest_command(argv)
    if is_pytest and junit_path is not None:
        # pytest 按自己的 cwd 写报告，而它不等于
        # harness 的 cwd；固定报告路径，后续才能解析到。
        junit_path = Path(junit_path).resolve()
        argv = argv + [f"--junitxml={junit_path}", "-p", "no:cacheprovider"]

    exit_code, output, timed_out, duration_ms = runner.run(
        argv, cwd=cwd, env=env, timeout_s=timeout_s
    )

    if len(output) > _LOG_CAP_CHARS:
        output = output[:_LOG_CAP_CHARS] + "\n...[truncated]"
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    Path(log_path).write_text(output, encoding="utf-8")

    return CommandResult(
        argv=argv,
        exit_code=exit_code,
        duration_ms=duration_ms,
        timed_out=timed_out,
        log_path=Path(log_path),
        junit_path=Path(junit_path) if junit_path is not None else None,
    )


def parse_junit(path: Path) -> list[TestCaseResult]:
    """Parse a pytest JUnit XML file into per-test statuses.

    Prefers the ``file`` attribute (pytest xunit2) to reconstruct exact node
    ids; falls back to ``classname`` when absent.
    """
    path = Path(path)
    if not path.exists():
        raise OracleError(f"junit xml not found: {path}")
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise OracleError(f"cannot parse junit xml {path}: {error}") from error

    results: list[TestCaseResult] = []
    for case in root.iter("testcase"):
        file_attr = case.get("file")
        name = case.get("name", "")
        if file_attr:
            node_id = f"{file_attr}::{name}"
        else:
            classname = case.get("classname", "")
            node_id = f"{classname}::{name}" if classname else name
        if not node_id:
            continue
        if case.find("failure") is not None or case.find("error") is not None:
            status: Literal["passed", "failed", "skipped"] = "failed"
        elif case.find("skipped") is not None:
            status = "skipped"
        else:
            status = "passed"
        results.append(TestCaseResult(node_id=node_id, status=status))
    return results


def canonical_node_id(node_id: str) -> str:
    """Normalize a node id across pytest JUnit dialects.

    pytest writes either ``file="tests/test_x.py"`` (xunit2) or
    ``classname="tests.test_x"`` depending on version and options, while the
    suite manifest declares ``tests/test_x.py::test_a``. Collapse both forms
    to a comparable ``tests/test_x::test_a`` key so collection checks do not
    depend on the runner's pytest version.
    """
    prefix, sep, name = node_id.rpartition("::")
    if not sep:
        return node_id.replace("\\", "/")
    raw = prefix.replace("\\", "/")
    if raw.endswith(".py"):
        raw = raw[:-3]
    return f"{raw.replace('.', '/')}::{name}"


def _node_id_matches(node_id: str, actual: dict[str, str]) -> bool:
    return canonical_node_id(node_id) in actual


def _junit_suite_errors(path: Path) -> int:
    """Read ``testsuite errors=`` attributes (collection / teardown errors).

    A pytest collection failure usually produces a JUnit file with zero
    testcases; ``total == 0`` already catches that. This is a second, explicit
    signal so the report says *why* the group is an infrastructure error.
    """
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return 0
    total = 0
    for suite in root.iter("testsuite"):
        try:
            total += int(suite.get("errors", "0"))
        except ValueError:
            continue
    return total


def evaluate_group(
    commands: list[list[str]],
    expected_ids: set[str] | None,
    verification_dir: Path,
    evidence_dir: Path,
    name: str,
    env: dict[str, str] | None = None,
    timeout_s: float = 60.0,
    runner: CommandRunner | None = None,
) -> OracleGroupResult:
    """Run one oracle group's commands and aggregate their JUnit results.

    JUnit ``testcase`` nodes are the verdict source of truth; ``exit_code``,
    collected-test count, skipped cases and suite-level errors are cross-checks
    so a collection failure can never be reported as a pass. See design.md
    §7.5.4 / §7.5.6.
    """
    run_env = env if env is not None else build_eval_env()
    evidence_dir = Path(evidence_dir).resolve()
    if not commands:
        # 声明为空的组（如未启用 hidden）不参与判定，
        # 区别于「命令执行了但一个用例都没收集到」。
        return OracleGroupResult(name=name, status="passed")
    all_cases: list[TestCaseResult] = []
    exit_codes: list[int] = []
    suite_errors = 0
    error_msg: str | None = None

    for index, argv in enumerate(commands):
        log_path = evidence_dir / f"{name}_{index}.log"
        junit_path = evidence_dir / f"{name}_{index}.xml"
        try:
            result = run_command(
                argv,
                verification_dir,
                run_env,
                timeout_s,
                log_path,
                junit_path,
                runner=runner,
            )
        except OracleError as error:
            error_msg = str(error)
            break
        exit_codes.append(result.exit_code)
        if result.timed_out:
            error_msg = f"{name} command timed out"
            break
        if result.exit_code != 0 and not junit_path.exists():
            error_msg = f"{name} command exited {result.exit_code} without junit xml"
            break
        try:
            all_cases.extend(parse_junit(junit_path))
        except OracleError as error:
            error_msg = str(error)
            break
        suite_errors += _junit_suite_errors(junit_path)

    if error_msg is not None:
        return OracleGroupResult(
            name=name,
            status="error",
            error=error_msg,
            cases=all_cases,
            exit_codes=exit_codes,
            suite_errors=suite_errors,
        )

    actual = {canonical_node_id(c.node_id): c.status for c in all_cases}
    missing = 0
    if expected_ids:
        missing = sum(1 for eid in expected_ids if not _node_id_matches(eid, actual))

    passed = sum(1 for c in all_cases if c.status == "passed")
    failed = sum(1 for c in all_cases if c.status == "failed")
    skipped = sum(1 for c in all_cases if c.status == "skipped")
    total = len(all_cases)
    nonzero = [code for code in exit_codes if code != 0]

    # 基础设施/数据问题优先于「模型没修好」，确保用例没真正执行时
    # 绝不判 resolved。declared 的 node-id 只校验是否被收集，
    # 其 failed 状态仍归入 failed（pristine 反证需要 F2P 失败）。
    if suite_errors > 0:
        status: Literal["passed", "failed", "error"] = "error"
        error_msg = f"{name} junit reports {suite_errors} suite-level error(s)"
    elif total == 0:
        status = "error"
        error_msg = f"{name} collected no testcases"
    elif missing > 0:
        status = "error"
        error_msg = f"{name} missing {missing} expected node-id(s)"
    elif skipped > 0:
        status = "error"
        error_msg = f"{name} has {skipped} skipped testcase(s)"
    elif failed > 0:
        status = "failed"
    elif nonzero:
        status = "error"
        error_msg = f"{name} exited {nonzero} with all testcases passed"
    else:
        status = "passed"

    return OracleGroupResult(
        name=name,
        status=status,
        total=total,
        passed=passed,
        failed=failed,
        skipped=skipped,
        missing=missing,
        cases=all_cases,
        error=error_msg,
        exit_codes=exit_codes,
        suite_errors=suite_errors,
    )


def evaluate_oracle(
    spec: OracleSpec,
    verification_dir: Path,
    evidence_dir: Path,
    env: dict[str, str] | None = None,
    timeout_s: float = 60.0,
    runner: CommandRunner | None = None,
) -> OracleEvaluation:
    """Evaluate all oracle groups; each runs even if an earlier group fails.

    ``expected_ids`` declared by the suite are passed through for every group
    that has them. Groups without a declaration (notably hidden, whose node-ids
    must stay out of public manifests) are still protected by the collection,
    skipped-case and exit-code cross-checks in :func:`evaluate_group`.
    """
    expected = spec.expected_ids
    f2p = evaluate_group(
        spec.f2p,
        set(expected.get("f2p", [])) or None,
        verification_dir,
        evidence_dir,
        "f2p",
        env,
        timeout_s,
        runner,
    )
    p2p = evaluate_group(
        spec.p2p,
        set(expected.get("p2p", [])) or None,
        verification_dir,
        evidence_dir,
        "p2p",
        env,
        timeout_s,
        runner,
    )
    hidden = evaluate_group(
        spec.hidden,
        set(expected.get("hidden", [])) or None,
        verification_dir,
        evidence_dir,
        "hidden",
        env,
        timeout_s,
        runner,
    )
    return OracleEvaluation(f2p=f2p, p2p=p2p, hidden=hidden)
