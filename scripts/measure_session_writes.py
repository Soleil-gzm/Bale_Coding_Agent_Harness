#!/usr/bin/env python3
"""测量一次长会话里 session 文件的总写入量。

用假模型连续调用 N 次 read_file，统计 SessionStore.save 每次写下的字节数。
这个数字是确定性的，不依赖真实模型，可以直接对比修复前后。
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bale import FakeModelClient, Bale, SessionStore, WorkspaceContext  # noqa: E402


def measure(steps):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "README.md").write_text("demo\n", encoding="utf-8")
        for index in range(steps):
            (root / f"f{index}.txt").write_text(f"line {index}\n", encoding="utf-8")
        store = SessionStore(root / ".bale" / "sessions")
        stats = {"saves": 0, "bytes": 0}
        original_save = store.save

        def counting_save(session):
            path = original_save(session)
            stats["saves"] += 1
            stats["bytes"] += path.stat().st_size
            return path

        store.save = counting_save
        outputs = [f'<tool>{{"name":"read_file","args":{{"path":"f{index}.txt"}}}}</tool>' for index in range(steps)]
        agent = Bale(
            model_client=FakeModelClient(outputs + ["<final>done</final>"]),
            workspace=WorkspaceContext.build(root),
            session_store=store,
            approval_policy="auto",
            max_steps=steps + 1,
        )
        agent.ask("read every file")
        session = json.loads(agent.session_path.read_text(encoding="utf-8"))
        stats["final_session_bytes"] = agent.session_path.stat().st_size
        stats["checkpoints_kept"] = len(session["checkpoints"]["items"])
        return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--steps", type=int, nargs="+", default=[10, 25, 50])
    args = parser.parse_args()
    print(json.dumps({str(steps): measure(steps) for steps in args.steps}, indent=2))


if __name__ == "__main__":
    main()
