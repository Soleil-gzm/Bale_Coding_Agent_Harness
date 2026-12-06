import asyncio
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import typer

from bale_harness.agent.approval import Decider, auto_approve
from bale_harness.agent.checkpoint import ShadowGit, ShadowGitError
from bale_harness.agent.cost import cost_rates_from_settings
from bale_harness.agent.loop import AgentLoop, RunResult, build_default_loop
from bale_harness.agent.messages import ToolCall, ToolSpec
from bale_harness.agent.report import build_report, markdown_to_html
from bale_harness.agent.sandbox import Sandbox, create_sandbox
from bale_harness.agent.security import WorkspaceError, WorkspaceGuard
from bale_harness.agent.session import SessionStore, TurnRecord
from bale_harness.agent.tools.code_search import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    format_hits,
)
from bale_harness.agent.tools.knowledge_search import build_knowledge_tools
from bale_harness.agent.tools.mcp import (
    McpConfigError,
    McpServerConfig,
    load_mcp_config,
    mcp_tools,
)
from bale_harness.agent.trace import JsonlTraceExporter, read_trace
from bale_harness.contracts import ApprovalMode, Turn
from bale_harness.eval.baseline import (
    DEFAULT_BASELINE_DIR,
    BaselineError,
    freeze_baseline,
)
from bale_harness.eval.compare import ComparisonVerdict, compare_reports
from bale_harness.eval.evidence import EvidenceLayout, write_manifest, write_report
from bale_harness.eval.manifest import build_manifest, pinned_eval_versions
from bale_harness.eval.oracle import CommandRunner, SandboxCommandRunner
from bale_harness.eval.report import render_markdown
from bale_harness.eval.runner import (
    EvalReport,
    PreflightResult,
    preflight_task,
    run_tasks,
)
from bale_harness.eval.task import (
    EXPECTED_CATEGORY_COUNTS,
    EvalTaskError,
    EvalTaskV2,
    load_suite,
    load_tasks,
    resolve_task_file,
    validate_suite_categories,
)
from bale_harness.providers import create_provider
from bale_harness.repo_index import HybridIndex, create_embedder, create_retriever
from bale_harness.settings import Settings
from bale_harness.turns import TurnRequest, build_turn

app = typer.Typer(no_args_is_help=True)
session_app = typer.Typer(no_args_is_help=True, help="Inspect persisted sessions.")
app.add_typer(session_app, name="session")
checkpoint_app = typer.Typer(
    no_args_is_help=True, help="Inspect and clean shadow git checkpoints."
)
app.add_typer(checkpoint_app, name="checkpoint")


def _console_decider(call: ToolCall, spec: ToolSpec) -> bool:
    """Ask a human to approve a side-effecting call; deny when not interactive."""
    if not sys.stdin.isatty():
        return False
    preview = ", ".join(f"{key}={value!r}" for key, value in call.arguments.items())
    return typer.confirm(f"Approve {spec.name}({preview})?")


async def _execute(
    loop: AgentLoop,
    turn: Turn,
    checkpoint: ShadowGit | None,
    *,
    resume: bool = False,
) -> RunResult:
    try:
        return await loop.run(turn, resume=resume)
    finally:
        if checkpoint is not None:
            await checkpoint.cleanup()


async def _load_resumable(session: SessionStore, session_id: UUID) -> TurnRecord | None:
    await session.init()
    return await session.load_resumable_turn(session_id)


async def _collect_report(
    store: SessionStore, session_id: UUID, trace_path: str | None
) -> str | None:
    turns = await store.list_turns(session_id)
    if not turns:
        return None
    executed = {turn.turn_id: await store.load_executed(turn.turn_id) for turn in turns}
    return build_report(
        session_id=session_id,
        workspace=turns[0].workspace,
        turns=turns,
        executed=executed,
        trace=read_trace(trace_path) if trace_path else [],
        memory=await store.load_memory(session_id),
    )


def _checkpoint_dir(
    session_db: Path,
    session_id: UUID,
    workspace: Path,
    explicit: Path | None,
) -> Path:
    """Pick a persistent shadow git dir that never lives inside the workspace."""
    if explicit is not None:
        return explicit.expanduser().resolve()
    candidate = (
        session_db.expanduser().resolve().parent / "checkpoints" / str(session_id)
    )
    if candidate.is_relative_to(workspace):
        return Path(tempfile.gettempdir()) / "bale" / "checkpoints" / str(session_id)
    return candidate


def _parse_session_id(value: str | None) -> UUID:
    if value is None:
        return uuid4()
    try:
        return UUID(value)
    except ValueError as error:
        raise typer.BadParameter(f"invalid session id: {value}") from error


async def _restore(shadow: ShadowGit, snapshot: str | None) -> str:
    baseline = await shadow.init()
    target = snapshot or baseline
    await shadow.restore(target)
    return target


@app.callback()
def main() -> None:
    """Bale Coding Agent Harness command line interface."""


@app.command("turn")
def turn_command(
    message: Annotated[str, typer.Option(..., help="Current user message")],
    workspace: Annotated[Path, typer.Option(..., help="Workspace path")],
    token_budget: Annotated[int, typer.Option(..., min=1)],
    repo_revision: Annotated[str | None, typer.Option()] = None,
    max_iterations: Annotated[int, typer.Option(min=1)] = 20,
    cost_budget: Annotated[float | None, typer.Option(min=0)] = None,
    time_budget: Annotated[float | None, typer.Option(min=0.001)] = None,
    approval_mode: Annotated[ApprovalMode, typer.Option()] = "approve_write",
) -> None:
    create_provider(Settings())
    request = TurnRequest(
        message=message,
        workspace=workspace,
        repo_revision=repo_revision,
        max_iterations=max_iterations,
        token_budget=token_budget,
        cost_budget=cost_budget,
        time_budget=time_budget,
        approval_mode=approval_mode,
    )
    typer.echo(build_turn(request).model_dump_json())


@app.command("search")
def search_command(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace directory to index and search",
        ),
    ],
    query: Annotated[str, typer.Option(..., help="Query text or identifiers")],
    limit: Annotated[
        int, typer.Option(min=1, max=MAX_LIMIT, help="Maximum number of hits")
    ] = DEFAULT_LIMIT,
    path: Annotated[
        str, typer.Option(help="Subdirectory to search, relative to the workspace")
    ] = ".",
    json_output: Annotated[
        bool, typer.Option("--json", help="Print hits as JSON")
    ] = False,
) -> None:
    """Rank workspace code chunks with a BM25 lexical index."""
    guard = WorkspaceGuard(workspace)
    try:
        root = guard.resolve(path)
    except WorkspaceError as error:
        raise typer.BadParameter(f"path escapes workspace: {path}") from error
    if not root.exists():
        raise typer.BadParameter(f"path not found: {path}")
    if not root.is_dir():
        raise typer.BadParameter(f"not a directory: {path}")

    settings = Settings()
    index = HybridIndex(
        root,
        embedder=create_embedder(settings),
        alpha=settings.retrieval_alpha,
        index_path=settings.retrieval_index_path,
    )
    hits = index.search(query, limit)
    if json_output:
        typer.echo(
            json.dumps(
                {
                    "query": query,
                    "path": path,
                    "indexed_files": index.file_count,
                    "indexed_chunks": index.chunk_count,
                    "vector_search": index.vector_enabled,
                    "hits": [
                        {
                            "path": hit.path,
                            "start_line": hit.start_line,
                            "end_line": hit.end_line,
                            "score": hit.score,
                            "snippet": hit.snippet,
                        }
                        for hit in hits
                    ],
                },
                ensure_ascii=False,
            )
        )
        return
    if not hits:
        typer.echo(f"no matches for {query.strip()!r}")
        return
    typer.echo(format_hits(hits))


@app.command("eval")
def eval_command(
    tasks: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            readable=True,
            help="JSON task file or directory containing tasks.json (v1 or v2)",
        ),
    ] = None,
    suite: Annotated[
        Path | None,
        typer.Option(
            exists=True,
            readable=True,
            help="Versioned suite manifest (schema_version 2) with golden tasks",
        ),
    ] = None,
    skip_preflight: Annotated[
        bool,
        typer.Option(
            "--skip-preflight",
            help="Skip data-quality preflight (F2P-fail / P2P-pass / gold-pass)",
        ),
    ] = False,
    no_category_check: Annotated[
        bool,
        typer.Option(
            "--no-category-check",
            help="Skip the suite category distribution check (5/6/3/3/3)",
        ),
    ] = False,
    artifacts_dir: Annotated[
        Path | None,
        typer.Option(
            "--artifacts-dir",
            help=(
                "Persist manifest.json, report.json/md, and per-task evidence "
                "under this directory"
            ),
        ),
    ] = None,
    repeat: Annotated[
        int,
        typer.Option(
            "--repeat",
            min=1,
            help="Run every task this many times (pass@k and stability checks)",
        ),
    ] = 1,
    compare_to: Annotated[
        Path | None,
        typer.Option(
            "--compare-to",
            exists=True,
            readable=True,
            help="Baseline report JSON to compare this run against",
        ),
    ] = None,
    treatment: Annotated[
        str | None,
        typer.Option(
            "--treatment",
            help=(
                "Declared changed dimension: harness/model/prompt/tooling/"
                "sandbox/dataset"
            ),
        ),
    ] = None,
    output: Annotated[
        Path | None, typer.Option(help="Write the Markdown report to this file")
    ] = None,
    json_output: Annotated[
        Path | None, typer.Option("--json", help="Write the JSON report to this file")
    ] = None,
    sandbox: Annotated[
        str | None,
        typer.Option(help="Execution sandbox for task commands: 'local' or 'docker'"),
    ] = None,
    sandbox_image: Annotated[
        str | None,
        typer.Option("--sandbox-image", help="Container image for the docker sandbox"),
    ] = None,
    allow_local: Annotated[
        bool,
        typer.Option(
            "--allow-local",
            help="Permit the non-hermetic local sandbox (marks hermetic=false)",
        ),
    ] = False,
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Override BALE_PROVIDER for this run ('fake' or 'openai')",
        ),
    ] = None,
    validate_only: Annotated[
        bool,
        typer.Option(
            "--validate-only",
            help="Run suite/category/preflight checks only; do not execute tasks",
        ),
    ] = False,
    freeze_baseline_name: Annotated[
        str | None,
        typer.Option(
            "--freeze-baseline",
            help="Freeze this run's report as the named baseline (no overwrite)",
        ),
    ] = None,
    supersede_baseline: Annotated[
        bool,
        typer.Option(
            "--supersede-baseline",
            help="Allow --freeze-baseline to replace an existing baseline",
        ),
    ] = False,
    baseline_reason: Annotated[
        str | None,
        typer.Option(
            "--baseline-reason",
            help="Reason recorded when superseding an existing baseline",
        ),
    ] = None,
    baseline_dir: Annotated[
        Path | None,
        typer.Option(
            "--baseline-dir",
            help="Directory for frozen baselines (default docs/evaluation/baselines)",
        ),
    ] = None,
) -> None:
    """Run fixed evaluation tasks on fixture copies and verify their checks."""
    if (tasks is None) == (suite is None):
        raise typer.BadParameter("specify exactly one of --tasks or --suite")
    if treatment is not None and compare_to is None:
        raise typer.BadParameter("--treatment requires --compare-to")
    suite_name: str | None = None
    suite_version: str | None = None
    try:
        if suite is not None:
            suite_manifest, task_list = load_suite(suite)
            suite_name = suite_manifest.suite
            suite_version = suite_manifest.suite_version
            task_file = resolve_task_file(suite)
            if not no_category_check:
                ok_counts, actual = validate_suite_categories(task_list)
                if not ok_counts:
                    expected_summary = ", ".join(
                        f"{c}={EXPECTED_CATEGORY_COUNTS[c]}"
                        for c in EXPECTED_CATEGORY_COUNTS
                    )
                    actual_summary = ", ".join(
                        f"{c}={actual.get(c, 0)}" for c in EXPECTED_CATEGORY_COUNTS
                    )
                    typer.echo(
                        "suite category check failed\n"
                        f"  expected: {expected_summary}\n"
                        f"  actual:   {actual_summary}"
                    )
                    raise typer.Exit(code=1)
        else:
            task_list = load_tasks(tasks)  # type: ignore[arg-type]
            task_file = resolve_task_file(tasks)  # type: ignore[arg-type]
    except EvalTaskError as error:
        raise typer.BadParameter(str(error)) from error
    if not task_list:
        raise typer.BadParameter(f"no tasks in {task_file}")
    task_file = task_file.resolve()

    settings = Settings()
    if provider is not None:
        if provider not in {"fake", "openai"}:
            raise typer.BadParameter("--provider must be 'fake' or 'openai'")
        try:
            settings = settings.model_copy(update={"provider": provider})
            settings = settings.validate_provider_credentials()
        except ValueError as error:
            raise typer.BadParameter(str(error)) from error

    # Preflight is a deterministic data-quality check (no model). It runs with
    # the host runner so it stays fast and available without Docker. Official
    # task validation does not need the container boundary: it uses gold patches,
    # not model output.
    preflight_results: list[PreflightResult] | None = None
    if not skip_preflight:
        base_dir = task_file.parent
        preflight_results = []
        failures: list[str] = []
        for task in task_list:
            if not isinstance(task, EvalTaskV2) or not task.gold_patch:
                continue
            result = preflight_task(task, base_dir)
            preflight_results.append(result)
            if not result.ok:
                failures.append(f"{task.id}: {result.error}")
        if failures:
            typer.echo("preflight failed:")
            for failure in failures:
                typer.echo(f"  - {failure}")
            raise typer.Exit(code=1)

    if validate_only:
        typer.echo("validate-only: suite, category, and preflight checks passed")
        raise typer.Exit(code=0)

    backend = sandbox or settings.sandbox_backend
    if backend not in {"local", "docker"}:
        raise typer.BadParameter(
            f"unsupported sandbox {backend!r}; use 'local' or 'docker'"
        )
    if backend == "local" and not allow_local:
        raise typer.BadParameter(
            "local sandbox is not hermetic; pass --allow-local to opt in"
        )
    if backend == "docker" and shutil.which("docker") is None:
        raise typer.BadParameter(
            "docker executable not found; install Docker or use --sandbox local"
        )
    image = sandbox_image or settings.sandbox_image
    repo_root = Path(__file__).resolve().parents[2]
    py_version, pytest_version = pinned_eval_versions(repo_root)
    # Docker eval runs are forced off-network; local keeps the settings value.
    eval_network = False if backend == "docker" else settings.sandbox_network
    image_digest: str | None = None
    if backend == "docker":
        probe = create_sandbox(
            "docker",
            task_file.parent,
            image=image,
            network=False,
            memory=settings.sandbox_memory,
            cpus=settings.sandbox_cpus,
            pids_limit=settings.sandbox_pids_limit,
            user=settings.sandbox_user,
        )
        image_digest = probe.image_digest
        oracle_image_digest = image_digest
        oracle_image_ref = probe.image_ref
    else:
        oracle_image_digest = None
        oracle_image_ref = None

    def sandbox_factory(workspace: Path) -> Sandbox:
        return create_sandbox(
            backend,
            workspace,
            image=image,
            network=eval_network,
            memory=settings.sandbox_memory,
            cpus=settings.sandbox_cpus,
            pids_limit=settings.sandbox_pids_limit,
            user=settings.sandbox_user,
        )

    # In docker mode the verifier gets its own fresh container per oracle
    # command, mounted on the verification workspace (not the agent workspace).
    # Evidence is bind-mounted read-write so JUnit XML survives container exit.
    def oracle_runner_factory(verification: Path, evidence: Path) -> CommandRunner:
        evidence.mkdir(parents=True, exist_ok=True)
        verifier_sandbox = create_sandbox(
            "docker",
            verification,
            image=image,
            network=False,
            memory=settings.sandbox_memory,
            cpus=settings.sandbox_cpus,
            pids_limit=settings.sandbox_pids_limit,
            user=settings.sandbox_user,
            writable_mounts=[(evidence, "/bale-evidence")],
        )
        return SandboxCommandRunner(verifier_sandbox, evidence_dir=evidence)

    active_oracle_factory = oracle_runner_factory if backend == "docker" else None

    layout = EvidenceLayout(artifacts_dir) if artifacts_dir is not None else None
    if layout is not None:
        layout.ensure()
    report: EvalReport = asyncio.run(
        run_tasks(
            task_list,
            task_file.parent,
            lambda _task: create_provider(settings),
            sandbox_factory,
            evidence_root=layout.root if layout is not None else None,
            repeat=repeat,
            preflight_results=preflight_results,
            cost_rates=cost_rates_from_settings(settings),
            oracle_runner_factory=active_oracle_factory,
        )
    )
    report.manifest = build_manifest(
        task_list,
        task_file.parent,
        settings,
        sandbox_backend=backend,
        sandbox_image=image,
        suite=suite_name,
        suite_version=suite_version,
        repeat=repeat,
        network=eval_network,
        image_digest=image_digest,
        oracle_execution=("container" if backend == "docker" else "host"),
        oracle_image_digest=oracle_image_digest,
        oracle_image_ref=oracle_image_ref,
        oracle_python_version=py_version,
        oracle_pytest_version=pytest_version,
    )
    if compare_to is not None:
        try:
            baseline = EvalReport.model_validate_json(
                compare_to.read_text(encoding="utf-8")
            )
        except ValueError as error:
            raise typer.BadParameter(f"invalid baseline report: {error}") from error
        report.comparison = compare_reports(baseline, report, treatment)
    if freeze_baseline_name is not None:
        try:
            written = freeze_baseline(
                report,
                freeze_baseline_name,
                baseline_dir=baseline_dir or DEFAULT_BASELINE_DIR,
                supersede=supersede_baseline,
                supersede_reason=baseline_reason,
            )
        except BaselineError as error:
            raise typer.BadParameter(str(error)) from error
        typer.echo(f"frozen baseline {freeze_baseline_name!r} -> {written}")
    markdown = render_markdown(report)
    if layout is not None and report.manifest is not None:
        write_manifest(layout, report.manifest)
        write_report(layout, report, markdown)
    if output is None:
        typer.echo(markdown)
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(markdown, encoding="utf-8")
    if json_output is not None:
        json_output.parent.mkdir(parents=True, exist_ok=True)
        json_output.write_text(
            report.model_dump_json(indent=2, exclude_none=True), encoding="utf-8"
        )
    if report.comparison is not None:
        comparison = report.comparison
        reasons = (
            f" ({', '.join(comparison.incompatible_reasons)})"
            if comparison.incompatible_reasons
            else ""
        )
        typer.echo(f"comparison: {comparison.verdict.value}{reasons}")
    typer.echo(
        f"passed {report.passed}/{report.total} "
        f"(failed {report.failed}, errors {report.errors})"
    )
    blocking = {ComparisonVerdict.INCOMPARABLE, ComparisonVerdict.REGRESSED}
    comparison_blocks = (
        report.comparison is not None and report.comparison.verdict in blocking
    )
    if not report.ok or comparison_blocks:
        raise typer.Exit(code=1)


@app.command("run")
def run_command(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace directory to operate on",
        ),
    ],
    message: Annotated[str | None, typer.Option(help="Current user message")] = None,
    token_budget: Annotated[int, typer.Option(min=1)] = 128000,
    max_iterations: Annotated[int, typer.Option(min=1, max=500)] = 20,
    cost_budget: Annotated[
        float | None,
        typer.Option(
            "--cost-budget",
            min=0,
            help=(
                "Maximum estimated cost for the run; requires configured "
                "input/output cost rates"
            ),
        ),
    ] = None,
    time_budget: Annotated[
        float | None,
        typer.Option(
            "--time-budget",
            min=0.001,
            help="Wall-clock budget in seconds for the whole run",
        ),
    ] = None,
    repo_revision: Annotated[str | None, typer.Option()] = None,
    approval_mode: Annotated[ApprovalMode, typer.Option()] = "approve_write",
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Approve every write and command without prompting"),
    ] = False,
    sandbox: Annotated[
        str | None,
        typer.Option(help="Execution sandbox: 'local' or 'docker'"),
    ] = None,
    sandbox_image: Annotated[
        str | None,
        typer.Option("--sandbox-image", help="Container image for the docker sandbox"),
    ] = None,
    shadow_git: Annotated[
        bool,
        typer.Option(
            "--shadow-git/--no-shadow-git",
            help="Snapshot the workspace in a private git directory",
        ),
    ] = True,
    session_db: Annotated[
        Path | None,
        typer.Option(help="SQLite database used to persist session state"),
    ] = None,
    session_id: Annotated[
        str | None, typer.Option(help="Session identifier (UUID)")
    ] = None,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume",
            help="Resume the latest unfinished turn in the given session",
        ),
    ] = False,
    trace: Annotated[
        str | None,
        typer.Option(help="Append JSONL trace events to this file"),
    ] = None,
    checkpoint_dir: Annotated[
        Path | None,
        typer.Option(help="Persistent shadow git directory (outside the workspace)"),
    ] = None,
    mcp_config: Annotated[
        Path | None,
        typer.Option(
            "--mcp-config",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="JSON file describing stdio MCP servers",
        ),
    ] = None,
) -> None:
    """Execute a ReAct run against the workspace."""
    if resume:
        if message is not None:
            raise typer.BadParameter("--resume cannot be combined with --message")
        if session_db is None or session_id is None:
            raise typer.BadParameter(
                "--resume requires both --session-db and --session-id"
            )
    elif message is None:
        raise typer.BadParameter("--message is required unless --resume is used")

    parsed_session_id = _parse_session_id(session_id)

    settings = Settings()
    backend = sandbox or settings.sandbox_backend
    if backend not in {"local", "docker"}:
        raise typer.BadParameter(
            f"unsupported sandbox {backend!r}; use 'local' or 'docker'"
        )
    exec_sandbox = create_sandbox(
        backend,
        workspace,
        image=sandbox_image or settings.sandbox_image,
        network=settings.sandbox_network,
        memory=settings.sandbox_memory,
        cpus=settings.sandbox_cpus,
        pids_limit=settings.sandbox_pids_limit,
        user=settings.sandbox_user,
    )
    provider = create_provider(settings)
    mcp_servers: list[McpServerConfig] = []
    if mcp_config is not None:
        try:
            mcp_servers = load_mcp_config(mcp_config)
        except McpConfigError as error:
            raise typer.BadParameter(str(error)) from error
    checkpoint: ShadowGit | None = None
    if shadow_git:
        if checkpoint_dir is not None or session_db is not None:
            directory = _checkpoint_dir(
                session_db or Path.cwd(),
                parsed_session_id,
                workspace,
                checkpoint_dir,
            )
            checkpoint = ShadowGit(workspace, directory)
        else:
            checkpoint = ShadowGit(workspace)
    approver: Decider = auto_approve if yes else _console_decider
    session = SessionStore(session_db) if session_db is not None else None
    trace_path = trace or settings.trace_path
    tracer = (
        JsonlTraceExporter(
            trace_path,
            max_bytes=settings.trace_max_bytes,
            backups=settings.trace_backups,
        )
        if trace_path
        else None
    )
    retriever = create_retriever(settings, workspace)
    search_embedder = create_embedder(settings)

    if resume:
        assert session is not None
        record = asyncio.run(_load_resumable(session, parsed_session_id))
        if record is None:
            raise typer.BadParameter(
                f"no unfinished turn for session {parsed_session_id}"
            )
        if Path(record.workspace) != workspace:
            raise typer.BadParameter(f"session belongs to workspace {record.workspace}")
        turn = record.to_turn()
    else:
        assert message is not None
        turn = Turn(
            message=message,
            workspace=workspace,
            session_id=parsed_session_id,
            token_budget=token_budget,
            cost_budget=cost_budget,
            max_iterations=max_iterations,
            time_budget=time_budget,
            repo_revision=repo_revision,
            approval_mode=approval_mode,
        )

    async def _run_with_tools() -> RunResult:
        async with mcp_tools(mcp_servers) as extra_tools:
            extra_tools.extend(
                build_knowledge_tools(
                    settings.knowledge_url,
                    default_collection=settings.knowledge_collection,
                )
            )
            loop = build_default_loop(
                provider,
                workspace,
                approval_mode=approval_mode,
                approver=approver,
                sandbox=exec_sandbox,
                checkpoint=checkpoint,
                session=session,
                context_window=settings.context_window,
                tracer=tracer,
                cost_rates=cost_rates_from_settings(settings),
                extra_tools=extra_tools,
                retriever=retriever,
                search_embedder=search_embedder,
                search_alpha=settings.retrieval_alpha,
                search_index_path=settings.retrieval_index_path,
            )
            return await _execute(loop, turn, checkpoint, resume=resume)

    result: RunResult = asyncio.run(_run_with_tools())
    typer.echo(result.model_dump_json())
    raise typer.Exit(code=0 if result.status == "completed" else 1)


@app.command("report")
def report_command(
    session_db: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="SQLite database with persisted session state",
        ),
    ],
    session_id: Annotated[str, typer.Option(help="Session identifier (UUID)")],
    trace: Annotated[
        Path | None, typer.Option(help="JSONL trace file to summarize")
    ] = None,
    output: Annotated[
        Path | None, typer.Option(help="Write the report to this file")
    ] = None,
    report_format: Annotated[
        str,
        typer.Option("--format", help="Report format: 'markdown' or 'html'"),
    ] = "markdown",
) -> None:
    """Render a Markdown or HTML report for a persisted session."""
    try:
        parsed_session_id = UUID(session_id)
    except ValueError as error:
        raise typer.BadParameter(f"invalid session id: {session_id}") from error
    if report_format not in {"markdown", "html"}:
        raise typer.BadParameter(
            f"unsupported format {report_format!r}; use 'markdown' or 'html'"
        )
    if trace is not None and not trace.exists():
        raise typer.BadParameter(f"trace file not found: {trace}")

    markdown = asyncio.run(
        _collect_report(
            SessionStore(session_db),
            parsed_session_id,
            str(trace) if trace is not None else None,
        )
    )
    if markdown is None:
        raise typer.BadParameter(f"no turns for session {parsed_session_id}")

    rendered = markdown if report_format == "markdown" else markdown_to_html(markdown)
    if output is None:
        typer.echo(rendered)
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8")
    typer.echo(f"wrote {output}")


@session_app.command("list")
def session_list(
    session_db: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="SQLite database with persisted session state",
        ),
    ],
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List stored sessions, most recently updated first."""
    sessions = asyncio.run(SessionStore(session_db).list_sessions())
    if json_output:
        typer.echo(
            json.dumps(
                [session.model_dump(mode="json") for session in sessions],
                ensure_ascii=False,
            )
        )
        return
    for session in sessions:
        typer.echo(
            f"{session.session_id}  turns={session.turns}"
            f"  updated={session.updated_at}  workspace={session.workspace}"
        )


@session_app.command("show")
def session_show(
    session_db: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="SQLite database with persisted session state",
        ),
    ],
    session_id: Annotated[str, typer.Option(help="Session identifier (UUID)")],
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show the turns stored for one session."""
    parsed = _parse_session_id(session_id)
    turns = asyncio.run(SessionStore(session_db).list_turns(parsed))
    if not turns:
        raise typer.BadParameter(f"no turns for session {parsed}")
    if json_output:
        typer.echo(
            json.dumps(
                [turn.model_dump(mode="json") for turn in turns],
                ensure_ascii=False,
            )
        )
        return
    typer.echo(f"session {parsed}")
    typer.echo(f"workspace {turns[0].workspace}")
    for turn in turns:
        typer.echo(
            f"{turn.turn_id}  {turn.status:<9} iterations={turn.iteration}"
            f" tools={turn.tool_calls} tokens={turn.usage.total_tokens}"
            f"  {turn.message}"
        )


@app.command("trace")
def trace_command(
    trace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="JSONL trace file to inspect",
        ),
    ],
    limit: Annotated[
        int, typer.Option(min=0, help="Print the last N events as JSON lines")
    ] = 0,
) -> None:
    """Summarize a JSONL trace file."""
    events = read_trace(trace)
    if not events:
        typer.echo("no events")
        return
    counts = Counter(event.event for event in events)
    typer.echo(f"events {len(events)}")
    for name in sorted(counts):
        typer.echo(f"{name} {counts[name]}")
    model_ms = sum(
        event.duration_ms or 0
        for event in events
        if event.event == "model_call" and event.duration_ms is not None
    )
    tool_ms = sum(
        event.duration_ms or 0
        for event in events
        if event.event == "tool_call" and event.duration_ms is not None
    )
    typer.echo(f"model_ms {model_ms}")
    typer.echo(f"tool_ms {tool_ms}")
    for event in events[-limit:] if limit else []:
        typer.echo(event.model_dump_json())


@app.command("chat")
def chat_command(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace directory to operate on",
        ),
    ],
    token_budget: Annotated[int, typer.Option(min=1)] = 128000,
    max_iterations: Annotated[int, typer.Option(min=1, max=500)] = 20,
    time_budget: Annotated[
        float | None,
        typer.Option(
            "--time-budget",
            min=0.001,
            help="Wall-clock budget in seconds for each turn",
        ),
    ] = None,
    approval_mode: Annotated[ApprovalMode, typer.Option()] = "approve_write",
    yes: Annotated[
        bool,
        typer.Option("--yes", help="Approve every write and command without prompting"),
    ] = False,
    sandbox: Annotated[
        str | None,
        typer.Option(help="Execution sandbox: 'local' or 'docker'"),
    ] = None,
    sandbox_image: Annotated[
        str | None,
        typer.Option("--sandbox-image", help="Container image for the docker sandbox"),
    ] = None,
    shadow_git: Annotated[
        bool,
        typer.Option(
            "--shadow-git/--no-shadow-git",
            help="Snapshot the workspace in a private git directory",
        ),
    ] = True,
    session_db: Annotated[
        Path | None,
        typer.Option(help="SQLite database used to persist session state"),
    ] = None,
    session_id: Annotated[
        str | None, typer.Option(help="Session identifier (UUID)")
    ] = None,
    checkpoint_dir: Annotated[
        Path | None,
        typer.Option(help="Persistent shadow git directory (outside the workspace)"),
    ] = None,
    mcp_config: Annotated[
        Path | None,
        typer.Option(
            "--mcp-config",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            help="JSON file describing stdio MCP servers",
        ),
    ] = None,
) -> None:
    """Run an interactive multi-turn session; type /exit to quit."""
    parsed_session_id = _parse_session_id(session_id)
    settings = Settings()
    backend = sandbox or settings.sandbox_backend
    if backend not in {"local", "docker"}:
        raise typer.BadParameter(
            f"unsupported sandbox {backend!r}; use 'local' or 'docker'"
        )
    exec_sandbox = create_sandbox(
        backend,
        workspace,
        image=sandbox_image or settings.sandbox_image,
        network=settings.sandbox_network,
        memory=settings.sandbox_memory,
        cpus=settings.sandbox_cpus,
        pids_limit=settings.sandbox_pids_limit,
        user=settings.sandbox_user,
    )
    provider = create_provider(settings)
    mcp_servers: list[McpServerConfig] = []
    if mcp_config is not None:
        try:
            mcp_servers = load_mcp_config(mcp_config)
        except McpConfigError as error:
            raise typer.BadParameter(str(error)) from error
    checkpoint: ShadowGit | None = None
    if shadow_git:
        if checkpoint_dir is not None or session_db is not None:
            checkpoint = ShadowGit(
                workspace,
                _checkpoint_dir(
                    session_db or Path.cwd(),
                    parsed_session_id,
                    workspace,
                    checkpoint_dir,
                ),
            )
        else:
            checkpoint = ShadowGit(workspace)
    approver: Decider = auto_approve if yes else _console_decider
    retriever = create_retriever(settings, workspace)
    search_embedder = create_embedder(settings)

    async def _drive() -> None:
        """Keep one async context alive so MCP sessions span every turn."""
        async with mcp_tools(mcp_servers) as extra_tools:
            extra_tools.extend(
                build_knowledge_tools(
                    settings.knowledge_url,
                    default_collection=settings.knowledge_collection,
                )
            )
            loop = build_default_loop(
                provider,
                workspace,
                approval_mode=approval_mode,
                approver=approver,
                sandbox=exec_sandbox,
                checkpoint=checkpoint,
                session=SessionStore(session_db) if session_db is not None else None,
                context_window=settings.context_window,
                cost_rates=cost_rates_from_settings(settings),
                extra_tools=extra_tools,
                retriever=retriever,
                search_embedder=search_embedder,
                search_alpha=settings.retrieval_alpha,
                search_index_path=settings.retrieval_index_path,
            )
            typer.echo(f"session {parsed_session_id} (type /exit to quit)")
            while True:
                try:
                    message = await asyncio.to_thread(
                        typer.prompt, "you", prompt_suffix="> "
                    )
                except (EOFError, KeyboardInterrupt):
                    typer.echo("")
                    break
                if message.strip() in {"/exit", "/quit"}:
                    break
                if not message.strip():
                    continue
                turn = Turn(
                    message=message,
                    workspace=workspace,
                    session_id=parsed_session_id,
                    token_budget=token_budget,
                    max_iterations=max_iterations,
                    time_budget=time_budget,
                    approval_mode=approval_mode,
                )
                result: RunResult = await loop.run(turn)
                typer.echo(
                    result.answer or f"[{result.status}] {result.error or ''}".rstrip()
                )

    try:
        asyncio.run(_drive())
    finally:
        if checkpoint is not None:
            asyncio.run(checkpoint.cleanup())


@app.command("undo")
def undo_command(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace directory to restore",
        ),
    ],
    session_id: Annotated[str, typer.Option(help="Session identifier (UUID)")],
    session_db: Annotated[
        Path | None,
        typer.Option(help="Session database used to derive the checkpoint directory"),
    ] = None,
    checkpoint_dir: Annotated[
        Path | None, typer.Option(help="Checkpoint directory to restore from")
    ] = None,
    snapshot: Annotated[
        str | None, typer.Option(help="Snapshot commit to restore (default: baseline)")
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", help="Restore without asking for confirmation")
    ] = False,
) -> None:
    """Restore the workspace from a persisted shadow git checkpoint."""
    parsed = _parse_session_id(session_id)
    if checkpoint_dir is None and session_db is None:
        raise typer.BadParameter("--checkpoint-dir or --session-db is required")
    directory = _checkpoint_dir(
        session_db or Path.cwd(), parsed, workspace, checkpoint_dir
    )
    if not (directory / "HEAD").exists():
        raise typer.BadParameter(f"no checkpoint at {directory}")
    if not yes and not typer.confirm(
        f"Restore {workspace} to {snapshot or 'the baseline'}?"
    ):
        raise typer.Exit(code=1)
    target = asyncio.run(_restore(ShadowGit(workspace, directory), snapshot))
    typer.echo(f"restored {workspace} to {target}")


def _checkpoint_target(
    workspace: Path,
    session_id: str,
    session_db: Path | None,
    checkpoint_dir: Path | None,
) -> Path:
    """Resolve the persistent checkpoint directory shared by the CLI commands."""
    if checkpoint_dir is None and session_db is None:
        raise typer.BadParameter("--checkpoint-dir or --session-db is required")
    parsed = _parse_session_id(session_id)
    return _checkpoint_dir(session_db or Path.cwd(), parsed, workspace, checkpoint_dir)


def _open_checkpoint(workspace: Path, directory: Path) -> ShadowGit:
    try:
        return ShadowGit(workspace, directory)
    except ShadowGitError as error:
        raise typer.BadParameter(str(error)) from error


@checkpoint_app.command("list")
def checkpoint_list(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace the checkpoint belongs to",
        ),
    ],
    session_id: Annotated[str, typer.Option(help="Session identifier (UUID)")],
    session_db: Annotated[
        Path | None,
        typer.Option(help="Session database used to derive the checkpoint directory"),
    ] = None,
    checkpoint_dir: Annotated[
        Path | None, typer.Option(help="Checkpoint directory to inspect")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List snapshot commits stored in a shadow git checkpoint."""
    directory = _checkpoint_target(workspace, session_id, session_db, checkpoint_dir)
    try:
        snapshots = asyncio.run(_open_checkpoint(workspace, directory).list_snapshots())
    except ShadowGitError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    if json_output:
        typer.echo(
            json.dumps(
                [snapshot.model_dump(mode="json") for snapshot in snapshots],
                ensure_ascii=False,
            )
        )
        return
    if not snapshots:
        typer.echo(f"no checkpoints at {directory}")
        return
    typer.echo(f"{len(snapshots)} snapshot(s) at {directory}")
    for snapshot in snapshots:
        typer.echo(f"{snapshot.commit[:12]}  {snapshot.created_at}  {snapshot.message}")


@checkpoint_app.command("clean")
def checkpoint_clean(
    workspace: Annotated[
        Path,
        typer.Option(
            ...,
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="Workspace the checkpoint belongs to",
        ),
    ],
    session_id: Annotated[str, typer.Option(help="Session identifier (UUID)")],
    session_db: Annotated[
        Path | None,
        typer.Option(help="Session database used to derive the checkpoint directory"),
    ] = None,
    checkpoint_dir: Annotated[
        Path | None, typer.Option(help="Checkpoint directory to delete")
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", help="Delete without asking for confirmation")
    ] = False,
) -> None:
    """Delete every snapshot stored in a shadow git checkpoint directory."""
    directory = _checkpoint_target(workspace, session_id, session_db, checkpoint_dir)
    if not (directory / "HEAD").exists():
        typer.echo(f"no checkpoints at {directory}")
        return
    if directory == workspace or workspace.is_relative_to(directory):
        raise typer.BadParameter(
            f"refusing to remove {directory}: it contains the workspace"
        )
    if not yes and not typer.confirm(f"Delete checkpoints at {directory}?"):
        raise typer.Exit(code=1)
    try:
        asyncio.run(_open_checkpoint(workspace, directory).remove())
    except ShadowGitError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(f"removed {directory}")
