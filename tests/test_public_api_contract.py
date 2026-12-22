from pathlib import Path

import bale
from bale import Bale, SessionStore, WorkspaceContext, build_agent, build_arg_parser, build_welcome, main


def test_public_api_exports_current_names_only():
    assert Bale is not None
    assert SessionStore is not None
    assert WorkspaceContext is not None
    assert callable(build_agent)
    assert callable(build_arg_parser)
    assert callable(build_welcome)
    assert callable(main)
    assert not hasattr(bale, "MiniAgent")
    assert "MiniAgent" not in bale.__all__


def test_build_agent_returns_bale(tmp_path):
    (tmp_path / "README.md").write_text("demo\n", encoding="utf-8")
    args = build_arg_parser().parse_args(["--cwd", str(tmp_path), "--approval", "auto"])

    agent = build_agent(args)

    assert isinstance(agent, Bale)


def test_lightweight_package_split_uses_package_paths_without_legacy_shims():
    from bale.evaluation.evaluator import BenchmarkEvaluator
    from bale.evaluation.metrics import run_context_ablation_v2
    from bale.features.memory import LayeredMemory
    from bale.providers.clients import FakeModelClient as ProviderFakeModelClient

    assert BenchmarkEvaluator is not None
    assert LayeredMemory is not None
    assert ProviderFakeModelClient is not None
    assert callable(run_context_ablation_v2)
    for legacy_module in ("evaluator.py", "metrics.py", "models.py", "memory.py"):
        assert not (Path("bale") / legacy_module).exists()


def test_packaging_discovers_bale_subpackages():
    pyproject_text = Path("pyproject.toml").read_text(encoding="utf-8")

    assert "[tool.setuptools.packages.find]" in pyproject_text
    assert 'include = ["bale*"]' in pyproject_text
