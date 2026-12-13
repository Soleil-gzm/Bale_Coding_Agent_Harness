"""Run one real DeepSeek-driven bug fix and capture video-ready artifacts.

Run from any directory with the ``bale-env`` conda environment::

    conda run -n bale-env python examples/demo/deepseek_video/run_demo.py

The API key is read from the repo-root ``.env`` (gitignored).  Nothing here
fakes a model response: the fix, tool calls, trace and diff all come from a
real ``bale run`` against a copy of the golden fixture.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / ".bale-demo" / "deepseek-video"
FIXTURE = ROOT / "examples" / "eval" / "golden" / "fixtures" / "edit-mutable-default"
WORKSPACE = STATE / "workspace"

MESSAGE = (
    "Collectors in this project leak state between calls. "
    "Find the cause and fix it without changing the public signature. "
    "Do not edit the tests."
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(cmd)}", flush=True)
    return subprocess.run(
        cmd, cwd=cwd, text=True, encoding="utf-8", capture_output=True, check=False
    )


def _check_api_key() -> tuple[str, str]:
    """Return (base_url, model) after asserting the key is filled in."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        raise SystemExit(f"missing {env_file}; copy .env.example and fill the key")
    values: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    key = values.get("BALE_OPENAI_API_KEY", "")
    if not key or key.startswith("sk-<"):
        raise SystemExit(
            "BALE_OPENAI_API_KEY is empty in .env — fill it in, then rerun. "
            "The key is never printed or written to any artifact."
        )
    return (
        values.get("BALE_OPENAI_BASE_URL", "https://api.deepseek.com/v1"),
        values.get("BALE_OPENAI_MODEL", "deepseek-chat"),
    )


def _same_tree(left: Path, right: Path) -> bool:
    left_files = {
        p.relative_to(left): p.read_bytes() for p in left.rglob("*") if p.is_file()
    }
    right_files = {
        p.relative_to(right): p.read_bytes() for p in right.rglob("*") if p.is_file()
    }
    return left_files == right_files


def main() -> None:
    base_url, model = _check_api_key()

    if STATE.exists():
        shutil.rmtree(STATE)
    STATE.mkdir(parents=True)
    shutil.copytree(FIXTURE, WORKSPACE)

    before = WORKSPACE / "collector.py"
    _write(STATE / "before" / "collector.py", before.read_text(encoding="utf-8"))

    baseline = _run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_collect_f2p.py"], WORKSPACE
    )
    _write(STATE / "baseline-f2p.txt", baseline.stdout + baseline.stderr)
    if baseline.returncode == 0:
        raise SystemExit("baseline F2P test unexpectedly passes — fixture is broken")
    print(f"baseline F2P: FAIL (expected, rc={baseline.returncode})", flush=True)

    session_id = str(uuid.uuid4())
    run = _run(
        [
            "bale",
            "run",
            "--workspace",
            str(WORKSPACE),
            "--message",
            MESSAGE,
            "--yes",
            "--sandbox",
            "local",
            "--max-iterations",
            "10",
            "--token-budget",
            "16384",
            "--time-budget",
            "300",
            "--trace",
            str(STATE / "trace.jsonl"),
            "--session-db",
            str(STATE / "sessions.db"),
            "--session-id",
            session_id,
        ],
        ROOT,
    )
    _write(STATE / "run.json", run.stdout)
    _write(STATE / "run.stderr.txt", run.stderr)
    if not run.stdout.strip():
        raise SystemExit(
            f"bale run produced no JSON (rc={run.returncode}):\n{run.stderr[-2000:]}"
        )
    result = json.loads(run.stdout)
    if result.get("status") != "completed":
        raise SystemExit(f"run status={result.get('status')}: {result.get('error')}")

    _write(STATE / "after" / "collector.py", before.read_text(encoding="utf-8"))
    tests_untouched = _same_tree(FIXTURE / "tests", WORKSPACE / "tests")

    report = _run(
        [
            "bale",
            "report",
            "--session-db",
            str(STATE / "sessions.db"),
            "--session-id",
            session_id,
            "--trace",
            str(STATE / "trace.jsonl"),
            "--output",
            str(STATE / "report.md"),
        ],
        ROOT,
    )
    _write(STATE / "report.stdout.txt", report.stdout + report.stderr)

    verify = _run([sys.executable, "-m", "pytest", "-q", "tests"], WORKSPACE)
    _write(STATE / "verify.txt", verify.stdout + verify.stderr)

    # A fresh `bale undo` process treats the shadow repo's HEAD as its
    # baseline, so restore the root commit explicitly to reach the pristine
    # fixture state.
    checkpoint_dir = STATE / "checkpoints" / session_id
    root = subprocess.run(
        [
            "git",
            "--git-dir",
            str(checkpoint_dir),
            "rev-list",
            "--max-parents=0",
            "HEAD",
        ],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    baseline_commit = root.stdout.strip().splitlines()[0] if root.stdout.strip() else ""

    undo_cmd = [
        "bale",
        "undo",
        "--workspace",
        str(WORKSPACE),
        "--session-id",
        session_id,
        "--session-db",
        str(STATE / "sessions.db"),
    ]
    if baseline_commit:
        undo_cmd += ["--snapshot", baseline_commit]
    undo_cmd.append("--yes")
    undo = _run(undo_cmd, ROOT)
    _write(STATE / "undo.txt", undo.stdout + undo.stderr)
    restored = before.read_text(encoding="utf-8") == (
        STATE / "before" / "collector.py"
    ).read_text(encoding="utf-8")

    manifest = {
        "captured_at": datetime.now(UTC).isoformat(),
        "provider": "openai-compatible",
        "base_url": base_url,
        "model": model,
        "task": "edit-mutable-default",
        "session_id": session_id,
        "status": result["status"],
        "iterations": result["iterations"],
        "tool_calls": result["tool_calls"],
        "total_tokens": result["usage"]["total_tokens"],
        "duration_ms": result["duration_ms"],
        "checkpoints": result["checkpoints"],
        "baseline_snapshot": baseline_commit,
        "baseline_f2p_rc": baseline.returncode,
        "verify_rc": verify.returncode,
        "tests_untouched": tests_untouched,
        "restored_to_baseline": restored,
        "undo_rc": undo.returncode,
    }
    _write(STATE / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    if verify.returncode != 0 or not tests_untouched or not restored:
        raise SystemExit("demo captured but a verification invariant failed")


if __name__ == "__main__":
    main()
