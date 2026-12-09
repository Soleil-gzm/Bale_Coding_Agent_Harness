"""Smoke test for the offline interview demo script."""

import importlib.util
from pathlib import Path


def _load_demo_module():
    script = Path(__file__).resolve().parents[1] / "examples/demo/scripted_run.py"
    spec = importlib.util.spec_from_file_location("bale_demo_script", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scripted_demo_completes_with_real_writes(capsys) -> None:
    module = _load_demo_module()
    module.main()
    out = capsys.readouterr().out
    assert '"status": "completed"' in out
    assert '"tool_calls": 2' in out
    assert "hello, {name}" in out
