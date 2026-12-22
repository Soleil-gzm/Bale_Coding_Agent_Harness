"""Structured tool execution for the agent runtime."""

from dataclasses import dataclass
import re

from .gitsafe import diff_git_control, git_control_snapshot
from .tools import SHELL_RISK_READ, classify_shell_command
from .workspace import WorkspaceContext, clip


@dataclass(frozen=True)
class ToolExecutionResult:
    content: str
    metadata: dict


def _security_event_type(message):
    if "path escapes workspace" in message:
        return "path_escape"
    if message.startswith("path is inside a protected directory: "):
        return "protected_path"
    if "dangerous command" in message:
        return "dangerous_command"
    return ""


def _metadata(
    tool_status,
    tool_error_code="",
    security_event_type="",
    risk_level="low",
    read_only=True,
    affected_paths=None,
    workspace_changed=False,
    workspace_fingerprint="",
    diff_summary=None,
    side_effects=False,
):
    result = {
        "tool_status": tool_status,
        "tool_error_code": tool_error_code,
        "security_event_type": security_event_type,
        "risk_level": risk_level,
        "read_only": read_only,
        "affected_paths": list(affected_paths or []),
        "workspace_changed": bool(workspace_changed),
        "side_effects": side_effects,
        "diff_summary": list(diff_summary or []),
    }
    if workspace_fingerprint:
        result["workspace_fingerprint"] = workspace_fingerprint
    return result


class ToolExecutor:
    def __init__(self, agent):
        self.agent = agent

    def execute(self, name, args):
        agent = self.agent
        agent.interrupted_tool_metadata = None
        if name == "delegate":
            agent.last_delegate_run_id = ""
        if agent.allowed_tools is not None and name not in agent.allowed_tools:
            return ToolExecutionResult(
                content=f"error: tool '{name}' is not allowed in this run",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="tool_not_allowed",
                    risk_level="high",
                    read_only=False,
                ),
            )

        tool = agent.tools.get(name)
        if tool is None:
            return ToolExecutionResult(
                content=f"error: unknown tool '{name}'",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="unknown_tool",
                    risk_level="high",
                    read_only=False,
                ),
            )

        try:
            agent.validate_tool(name, args)
        except Exception as exc:
            example = agent.tool_example(name)
            message = f"error: invalid arguments for {name}: {exc}"
            if example:
                message += f"\nexample: {example}"
            return ToolExecutionResult(
                content=message,
                metadata=_metadata(
                    "rejected",
                    tool_error_code="invalid_arguments",
                    security_event_type=_security_event_type(str(exc)),
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        if agent.repeated_tool_call(name, args):
            return ToolExecutionResult(
                content=f"error: repeated identical tool call for {name}; choose a different tool or return a final answer",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="repeated_identical_call",
                    risk_level="high" if tool["risky"] else "low",
                    read_only=not tool["risky"],
                ),
            )

        read_shell = name == "run_shell" and classify_shell_command(args.get("command", "")) == SHELL_RISK_READ
        needs_approval = tool["risky"]
        if read_shell and not agent.read_only:
            # 只读命令免审批，但下面的前后快照照做：白名单万一漏判，改动也会被记下来。
            needs_approval = False
        if needs_approval and not agent.approve(name, args):
            timed_out = getattr(agent, "last_approval_outcome", "") == "timeout"
            return ToolExecutionResult(
                content=f"error: approval {'timed out' if timed_out else 'denied'} for {name}",
                metadata=_metadata(
                    "rejected",
                    tool_error_code="approval_timeout" if timed_out else "approval_denied",
                    security_event_type="read_only_block" if agent.read_only else "approval_denied",
                    risk_level="high",
                    read_only=False,
                ),
            )

        extra_paths = (agent.path(args["path"]),) if name in {"write_file", "patch_file"} else ()
        # 写类 shell 和其他高风险工具可能写进任何目录，快照要带上依赖和工具缓存才能报出改动。
        # 有哈希缓存，多出来的主要是 stat 开销。只读命令和 write_file/patch_file 仍跳过这些目录。
        def capture_snapshot():
            if not tool["risky"]:
                return {}
            return agent.capture_workspace_snapshot(extra_paths, include_skipped_dirs=not (read_shell or extra_paths))

        def post_tool_fingerprint():
            if changed_externally:
                # 工具元数据记录实际指纹，检查点保留旧指纹供下一轮比较。
                return WorkspaceContext.build(agent.root).fingerprint()
            if tool["risky"]:
                agent.sync_workspace_facts()
            return agent.workspace.fingerprint()

        changed_externally = tool["risky"] and agent.workspace_changed_externally()
        side_effects = tool["risky"] and not read_shell
        before_snapshot = capture_snapshot()
        before_control = git_control_snapshot(agent.root) if tool["risky"] else None

        def report_git_changes(metadata):
            if before_control is not None:
                changes = diff_git_control(before_control, git_control_snapshot(agent.root))
                if changes:
                    metadata["git_control_changes"] = changes
                    if not metadata["security_event_type"]:
                        metadata["security_event_type"] = "git_control_changed"

        after_snapshot = before_snapshot
        try:
            content = clip(tool["run"](args))
            after_snapshot = capture_snapshot()
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            tool_status = "ok"
            tool_error_code = ""
            if name == "run_shell":
                match = re.search(r"exit_code:\s*(-?\d+)", content)
                exit_code = int(match.group(1)) if match else 0
                if exit_code != 0 and workspace_changed:
                    tool_status = "partial_success"
                    tool_error_code = "tool_partial_success"
                elif exit_code != 0:
                    tool_status = "error"
                    tool_error_code = "tool_failed"
            agent.update_memory_after_tool(name, args, content)
            metadata = _metadata(
                tool_status,
                tool_error_code=tool_error_code,
                risk_level="high" if tool["risky"] else "low",
                read_only=not tool["risky"],
                side_effects=side_effects,
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=post_tool_fingerprint(),
                diff_summary=diff_summary,
            )
            report_git_changes(metadata)
            agent.record_process_note_for_tool(name, metadata)
        except KeyboardInterrupt:
            metadata = _metadata(
                "interrupted",
                tool_error_code="interrupted",
                risk_level="high" if tool["risky"] else "low",
                read_only=not tool["risky"],
                side_effects=side_effects,
            )
            try:
                report_git_changes(metadata)
                if tool["risky"]:
                    after_snapshot = capture_snapshot()
                    affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
                    metadata.update(affected_paths=affected_paths, diff_summary=diff_summary, workspace_changed=bool(affected_paths))
                metadata["workspace_fingerprint"] = post_tool_fingerprint()
            except Exception:
                # 尽量保留中断前的改动，采集失败也不能覆盖原来的中断。
                pass
            agent.interrupted_tool_metadata = metadata
            agent._last_tool_result_metadata = metadata
            raise
        except Exception as exc:
            after_snapshot = capture_snapshot()
            affected_paths, diff_summary = agent.diff_workspace_snapshots(before_snapshot, after_snapshot)
            workspace_changed = bool(affected_paths)
            metadata = _metadata(
                "partial_success" if workspace_changed else "error",
                tool_error_code="tool_partial_success" if workspace_changed else "tool_failed",
                security_event_type=_security_event_type(str(exc)),
                risk_level="high" if tool["risky"] else "low",
                read_only=not tool["risky"],
                side_effects=side_effects,
                affected_paths=affected_paths,
                workspace_changed=workspace_changed,
                workspace_fingerprint=post_tool_fingerprint(),
                diff_summary=diff_summary,
            )
            report_git_changes(metadata)
            agent.record_process_note_for_tool(name, metadata)
            content = f"error: tool {name} failed: {exc}"

        if changes := metadata.get("git_control_changes"):
            content += (
                "\nwarning: this call changed git control files: " + ", ".join(changes)
                + ". Programs configured there run on later git commands. bale did not undo the change and has shown it to the user."
            )

        if name == "delegate" and agent.last_delegate_run_id:
            metadata["child_run_id"] = agent.last_delegate_run_id
        return ToolExecutionResult(content=content, metadata=metadata)
