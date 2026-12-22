"""Stable prompt prefix construction."""

import hashlib
import json
import textwrap
from dataclasses import dataclass

from .workspace import now


@dataclass
class PromptPrefix:
    # prefix 除了文本本身，还带一小份元数据，
    # 这样 runtime 才能明确判断 prefix 是否可以复用。
    text: str
    hash: str
    workspace_fingerprint: str
    tool_signature: str
    built_at: str


def tool_signature(tools):
    payload = []
    for name in sorted(tools):
        tool = tools[name]
        payload.append(
            {
                "name": name,
                "schema": tool["schema"],
                "risky": tool["risky"],
                "description": tool["description"],
            }
        )
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


NATIVE_RULES = """\
Rules:
- Use tools instead of guessing about the workspace.
- Call at most one tool per reply. Tool definitions are attached to this request.
- When the task is done, reply with the final answer as plain text and no tool call.
- Never invent tool results.
- Keep answers concise and concrete.
- If the user asks you to create or update a specific file and the path is clear, use write_file or patch_file instead of repeatedly listing files.
- Before writing tests for existing code, read the implementation first.
- When writing tests, match the current implementation unless the user explicitly asked you to change the code.
- New files should be complete and runnable, including obvious imports.
- Do not repeat the same tool call with the same arguments if it did not help. Choose a different tool or return a final answer.
- Tools whose description says they require approval may be denied; if so, choose another approach."""


def _native_prefix_text(workspace, tools, extra_sections):
    # 原生协议下工具定义（含是否需要审批）全部通过 API 的 tools 字段发送，
    # prefix 里不再列工具，也不再教模型写 <tool> 标签。工具再多，prefix 也不变长。
    del tools
    return "\n\n".join(
        [
            "You are bale, a small local coding agent working inside a local repository.",
            NATIVE_RULES,
            *extra_sections,
            workspace.text(),
        ]
    ).strip()


def build_prompt_prefix(workspace, tools, built_at=None, tool_protocol="text", extra_sections=()):
    # extra_sections 是可选的附加段落，例如 skill 目录；空字符串会被跳过。
    extra_sections = [section for section in extra_sections if section]
    if tool_protocol == "native":
        text = _native_prefix_text(workspace, tools, extra_sections)
        return PromptPrefix(
            text=text,
            hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            workspace_fingerprint=workspace.fingerprint(),
            tool_signature=tool_signature(tools),
            built_at=built_at or now(),
        )
    tool_lines = []
    for name, tool in tools.items():
        fields = ", ".join(f"{key}: {value}" for key, value in tool["schema"].items())
        risk = "approval required" if tool["risky"] else "safe"
        tool_lines.append(f"- {name}({fields}) [{risk}] {tool['description']}")
    tool_text = "\n".join(tool_lines)
    examples = "\n".join(
        [
            '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
            '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":80}}</tool>',
            '<tool name="write_file" path="binary_search.py"><content>def binary_search(nums, target):\n    return -1\n</content></tool>',
            '<tool name="patch_file" path="binary_search.py"><old_text>return -1</old_text><new_text>return mid</new_text></tool>',
            '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest python -m pytest -q","timeout":20}}</tool>',
            "<final>Done.</final>",
        ]
    )
    # prefix 可以理解成 agent 的“工作手册”：
    # 它是谁、工具怎么调用、当前仓库是什么状态，都写在这里。
    text = textwrap.dedent(
        f"""\
        You are bale, a small local coding agent working inside a local repository.

        Rules:
        - Use tools instead of guessing about the workspace.
        - Return exactly one <tool>...</tool> or one <final>...</final>.
        - Tool calls must look like:
          <tool>{{"name":"tool_name","args":{{...}}}}</tool>
        - For write_file and patch_file with multi-line text, prefer XML style:
          <tool name="write_file" path="file.py"><content>...</content></tool>
        - Final answers must look like:
          <final>your answer</final>
        - Never invent tool results.
        - Keep answers concise and concrete.
        - If the user asks you to create or update a specific file and the path is clear, use write_file or patch_file instead of repeatedly listing files.
        - Before writing tests for existing code, read the implementation first.
        - When writing tests, match the current implementation unless the user explicitly asked you to change the code.
        - New files should be complete and runnable, including obvious imports.
        - Do not repeat the same tool call with the same arguments if it did not help. Choose a different tool or return a final answer.
        - Required tool arguments must not be empty. Do not call read_file, write_file, patch_file, run_shell, or delegate with args={{}}.

        Tools:
        {tool_text}

        Valid response examples:
        {examples}

        {workspace.text()}
        """
    ).strip()
    if extra_sections:
        text = text + "\n\n" + "\n\n".join(extra_sections)
    signature = tool_signature(tools)
    return PromptPrefix(
        text=text,
        hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        workspace_fingerprint=workspace.fingerprint(),
        tool_signature=signature,
        built_at=built_at or now(),
    )
