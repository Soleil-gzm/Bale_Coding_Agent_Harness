import subprocess
import sys
from pathlib import Path

import mini_bale


def test_mini_bale_module_and_public_exports():
    assert mini_bale.Bale is not None
    assert mini_bale.FakeModelClient is not None
    assert not hasattr(mini_bale, "MiniAgent")
    result = subprocess.run(
        [sys.executable, "-m", "mini_bale", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Teaching-sized Bale agent harness" in result.stdout


def test_readme_main_mapping_points_to_existing_files():
    repo_root = Path(__file__).resolve().parents[3]
    main_files = [
        "bale/cli.py",
        "bale/runtime.py",
        "bale/agent_loop.py",
        "bale/context_manager.py",
        "bale/providers/clients.py",
        "bale/tool_executor.py",
        "bale/tools.py",
        "bale/task_state.py",
        "bale/run_store.py",
        "bale/workspace.py",
    ]
    for path in main_files:
        assert (repo_root / path).exists()
