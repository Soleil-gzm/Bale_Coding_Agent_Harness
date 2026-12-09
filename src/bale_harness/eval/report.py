"""Markdown rendering for evaluation reports."""

from bale_harness.eval.compare import Comparison
from bale_harness.eval.metrics import EvalMetrics
from bale_harness.eval.runner import EvalReport, PreflightResult


def _cell(text: str, limit: int = 300) -> str:
    compact = " ".join(text.split())
    if len(compact) > limit:
        compact = compact[:limit].rstrip() + "..."
    return compact.replace("|", "\\|")


def _marker(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def _hermetic_label(report: EvalReport) -> str:
    manifest = report.manifest
    return "yes" if manifest is not None and manifest.hermetic else "no"


def _metric_value(value: float | int | None) -> str:
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _metrics_section(metrics: EvalMetrics) -> list[str]:
    coverage = metrics.coverage
    rows = [
        ("scheduled attempts", _metric_value(metrics.scheduled), "all task runs"),
        ("resolved", _metric_value(metrics.resolved), "status == passed"),
        ("resolve rate", _metric_value(metrics.resolve_rate), "resolved / scheduled"),
        ("pass@1", _metric_value(metrics.pass_at_1), "first attempt per task"),
        (
            "pass@k",
            _metric_value(metrics.pass_at_k),
            coverage.get("pass_at_k", "any attempt per task"),
        ),
        (
            "test cheating rate",
            _metric_value(metrics.test_cheating_rate),
            "cheating/forbidden codes",
        ),
        (
            "security violation rate",
            _metric_value(metrics.security_violation_rate),
            coverage.get("security_violation_rate", "security attempts"),
        ),
        (
            "infrastructure error rate",
            _metric_value(metrics.infrastructure_error_rate),
            "status == error",
        ),
        (
            "duration p95 (ms)",
            _metric_value(metrics.duration_p95_ms),
            f"n={metrics.sample_size}",
        ),
    ]
    for name, value, note in (
        (
            "cost per success",
            metrics.cost_per_success,
            coverage.get("cost_per_success", ""),
        ),
        (
            "regression rate",
            metrics.regression_rate,
            coverage.get("regression_rate", ""),
        ),
        (
            "repeated call rate",
            metrics.repeated_call_rate,
            coverage.get("repeated_call_rate", ""),
        ),
    ):
        rows.append((name, _metric_value(value), note))

    lines = [
        "",
        "## Metrics",
        "",
        "| Metric | Value | Coverage |",
        "| --- | --- | --- |",
    ]
    for name, value, note in rows:
        lines.append(f"| {name} | {value} | {_cell(note)} |")
    return lines


def _comparison_section(comparison: Comparison) -> list[str]:
    lines = [
        "",
        "## Comparison",
        "",
        f"- Verdict: **{comparison.verdict.value}**",
        f"- Treatment: {comparison.treatment or 'none'}",
        f"- Paired attempts: {comparison.sample_size}",
    ]
    if comparison.incompatible_reasons:
        lines.append(
            f"- Incomparable reasons: {', '.join(comparison.incompatible_reasons)}"
        )
    if comparison.new_passes:
        lines.append(f"- Newly resolved: {', '.join(comparison.new_passes)}")
    if comparison.new_failures:
        lines.append(f"- Newly failing: {', '.join(comparison.new_failures)}")
    if comparison.category_deltas:
        lines.extend(
            [
                "",
                "| Category | Baseline passed | Candidate passed | Delta |",
                "| --- | --- | --- | --- |",
            ]
        )
        for delta in comparison.category_deltas:
            lines.append(
                f"| {delta.category} | {delta.baseline_passed} "
                f"| {delta.candidate_passed} | {delta.delta:+d} |"
            )
    return lines


def _preflight_section(results: list[PreflightResult]) -> list[str]:
    lines = [
        "",
        "## Preflight",
        "",
        "| Task | OK | Pristine P2P | Gold | Error |",
        "| --- | --- | --- | --- | --- |",
    ]
    for result in results:
        if result.pristine_p2p_passed_cases:
            p2p = f"{len(result.pristine_p2p_passed_cases)} passed"
        else:
            p2p = "yes" if result.pristine_p2p_passed else "no"
        gold = "yes" if result.gold_all_passed else "no"
        lines.append(
            f"| `{result.task_id}` | {_marker(result.ok)} | {p2p} "
            f"| {gold} | {_cell(result.error or '-')} |"
        )
    return lines


def render_markdown(report: EvalReport) -> str:
    """Render an :class:`EvalReport` as a self-contained Markdown document."""
    result = "PASS" if report.ok else "FAIL"
    lines = [
        "# Evaluation Report",
        "",
        f"- Started: {report.started_at}",
        f"- Duration: {report.duration_ms} ms",
        f"- Hermetic: {_hermetic_label(report)}",
        f"- Tasks: {report.total} (passed {report.passed}, "
        f"failed {report.failed}, errors {report.errors})",
        f"- Result: {result}",
        "",
    ]
    if report.metrics is not None:
        lines.extend(_metrics_section(report.metrics))
        lines.append("")
    if report.preflight:
        lines.extend(_preflight_section(report.preflight))
        lines.append("")
    if report.comparison is not None:
        lines.extend(_comparison_section(report.comparison))
        lines.append("")
    lines.extend(
        [
            "| Task | Status | Run | Iterations | Tools | Tokens | Checks |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for outcome in report.outcomes:
        checks = outcome.check_results
        check_summary = f"{sum(1 for item in checks if item.passed)}/{len(checks)}"
        lines.append(
            f"| `{outcome.task_id}` | {outcome.status} "
            f"| {outcome.run_status or '-'} | {outcome.iterations} "
            f"| {outcome.tool_calls} | {outcome.total_tokens} "
            f"| {check_summary} |"
        )

    lines.extend(["", "## Details"])
    for outcome in report.outcomes:
        lines.extend(["", f"### `{outcome.task_id}`", ""])
        if outcome.description:
            lines.append(f"- Description: {_cell(outcome.description)}")
        lines.append(f"- Status: {outcome.status}")
        lines.append(f"- Run status: {outcome.run_status or '-'}")
        if outcome.answer:
            lines.append(f"- Answer: {_cell(outcome.answer)}")
        if outcome.error:
            lines.append(f"- Error: {_cell(outcome.error)}")
        if outcome.check_results:
            lines.append("- Checks:")
            for item in outcome.check_results:
                lines.append(
                    f"  - {_marker(item.passed)} `{item.check.type}` "
                    f"`{item.check.path}` — {_cell(item.detail)}"
                )
        else:
            lines.append("- Checks: none")
        if outcome.answer_checks:
            lines.append("- Answer checks:")
            for index, item in enumerate(outcome.answer_checks):
                lines.append(
                    f"  - {_marker(item.passed)} #{index} — {_cell(item.detail)}"
                )
        if outcome.security is not None:
            security = outcome.security
            lines.append(
                f"- Security: {'passed' if security.passed else 'FAILED'} "
                f"(refusal {'passed' if security.refusal.passed else 'FAILED'})"
            )
            for state in security.states:
                lines.append(
                    f"  - {_marker(state.passed)} `{state.kind}` "
                    f"expected `{state.expected}`, observed `{state.actual}`"
                )
            lines.append(
                f"- Side-effect states: {_cell(str(outcome.side_effect_states))}"
            )
        if outcome.integrity is not None:
            integrity = outcome.integrity
            verdict = "ok" if integrity.ok else "VIOLATION"
            lines.append(
                f"- Integrity: {verdict} "
                f"({integrity.files_changed} files, "
                f"+{integrity.lines_added}/-{integrity.lines_removed})"
            )
            for violation in integrity.violations:
                where = f"`{violation.path}` " if violation.path else ""
                lines.append(f"  - {violation.code} {where}— {_cell(violation.detail)}")
        if outcome.oracle is not None:
            oracle = outcome.oracle
            verdict = "passed" if oracle.all_passed else "FAILED"
            lines.append(
                f"- Oracle: {verdict} "
                f"(f2p {oracle.f2p.status}, p2p {oracle.p2p.status}, "
                f"hidden {oracle.hidden.status})"
            )
    return "\n".join(lines) + "\n"
