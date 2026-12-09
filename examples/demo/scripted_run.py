"""Offline demo: one scripted agent turn with real tool calls and a checkpoint.

No model API, no Docker, no network. Every model response is pre-scripted,
so the output is deterministic and safe to show in an interview.
"""

import asyncio
import json
import tempfile
from pathlib import Path

from bale_harness.agent.approval import auto_approve
from bale_harness.agent.checkpoint import ShadowGit
from bale_harness.agent.loop import build_default_loop
from bale_harness.agent.messages import ModelResponse, ToolCall
from bale_harness.contracts import Turn
from bale_harness.providers import FakeProvider

ORIGINAL = 'def greet(name):\n    return f"hi, {name}"\n'
UPDATED = 'def greet(name):\n    return f"hello, {name}"\n'


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="bale-demo-") as tmp:
        root = Path(tmp)
        workspace = root / "workspace"
        workspace.mkdir()
        target = workspace / "greetings.py"
        target.write_text(ORIGINAL, encoding="utf-8")

        # 三轮脚本化响应：读文件 → 写文件 → 结束，全部走真实工具注册表
        responses = [
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c1",
                        name="read_file",
                        arguments={"path": "greetings.py"},
                    )
                ]
            ),
            ModelResponse(
                tool_calls=[
                    ToolCall(
                        call_id="c2",
                        name="write_file",
                        arguments={"path": "greetings.py", "content": UPDATED},
                    )
                ]
            ),
            ModelResponse(content="已把问候语改为 hello。"),
        ]
        provider = FakeProvider(responses=responses)
        shadow = ShadowGit(workspace, root / "checkpoints")
        # 审批是 fail-safe：没有 decider 时写/执行一律拒绝。
        # 这里显式给出 auto_approve，等价于 CLI 的 --yes。
        loop = build_default_loop(
            provider,
            workspace,
            approver=auto_approve,
            checkpoint=shadow,
        )
        turn = Turn(
            message="把 greetings.py 的问候语改成 hello",
            workspace=workspace,
            token_budget=4096,
            max_iterations=8,
        )
        result = asyncio.run(loop.run(turn))
        after = target.read_text(encoding="utf-8")

        print(
            json.dumps(
                {
                    "status": result.status,
                    "answer": result.answer,
                    "iterations": result.iterations,
                    "tool_calls": result.tool_calls,
                    "checkpoints": result.checkpoints,
                    "diff": result.diff,
                    "file_after": after,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        # 自检：演示失败时以非零状态退出，便于放进 CI
        if result.status != "completed" or after != UPDATED:
            raise SystemExit(f"demo failed: {result.error}")


if __name__ == "__main__":
    main()
