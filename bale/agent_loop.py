"""Agent control loop extracted from the runtime facade."""

import json
import time

from .checkpoint import CHECKPOINT_NONE_STATUS, CHECKPOINT_PARTIAL_STALE_STATUS, CHECKPOINT_WORKSPACE_MISMATCH_STATUS
from .task_state import STATUS_RUNNING, TaskState
from .tool_executor import _metadata
from .workspace import clip, now


class AgentLoop:
    def __init__(self, agent):
        self.agent = agent

    def _persist_model_failure(self, task_state, user_message, exc, run_started_at, prompt_metadata):
        agent = self.agent
        error_text = agent.redact_text(str(exc))
        final = f"Model request failed: {error_text}"
        task_state.stop_model_error(final)
        agent.run_store.write_task_state(task_state)
        checkpoint = agent.create_checkpoint(task_state, user_message, trigger="model_error")
        agent.run_store.write_task_state(task_state)
        agent.emit_trace(
            task_state,
            "model_failed",
            {
                "error": error_text,
                "completion_metadata": dict(agent.last_completion_metadata),
            },
        )
        agent.emit_trace(
            task_state,
            "run_finished",
            {
                "status": task_state.status,
                "stop_reason": task_state.stop_reason,
                "final_answer": final,
                "checkpoint_id": checkpoint["checkpoint_id"],
                "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
            },
        )
        agent.last_prompt_metadata = dict(prompt_metadata)
        agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))

    def _call_model(self, prompt, prompt_cache_key, prompt_cache_retention, purpose):
        """按工具协议调用模型，返回 (raw, kind, payload)。raw 是要存档的原始回复文本。"""
        agent = self.agent
        if agent.tool_protocol != "native":
            raw = agent.model_client.complete(
                prompt,
                agent.max_new_tokens,
                prompt_cache_key=prompt_cache_key,
                prompt_cache_retention=prompt_cache_retention,
            )
            kind, payload = agent.parse(raw)
            return raw, kind, payload
        # 原生协议：稳定 prefix 作为 system，其余（记忆、历史、当前请求）作为 user 消息。
        # 收尾阶段不再提供工具，模型只能给文字答案。
        system = agent.context_manager.last_prefix_text
        user = prompt[len(system):].lstrip() if prompt.startswith(system) else prompt
        tools = [] if purpose == "finalization" else agent.native_tool_definitions()
        turn = agent.model_client.complete_with_tools(
            system,
            user,
            tools,
            agent.max_new_tokens,
            prompt_cache_key=prompt_cache_key,
            prompt_cache_retention=prompt_cache_retention,
        )
        kind, payload = agent.parse_native(turn)
        return json.dumps(turn, ensure_ascii=False, sort_keys=True), kind, payload

    def _request_model(self, task_state, user_message, prompt, prompt_metadata, run_started_at, purpose):
        agent = self.agent
        prompt_sha256 = agent.run_store.write_blob(task_state, agent.redact_text(prompt))
        agent.emit_trace(
            task_state,
            "model_requested",
            {
                "prompt_sha256": prompt_sha256,
                "attempts": task_state.attempts,
                "tool_steps": task_state.tool_steps,
                "prompt_cache_key": prompt_metadata.get("prompt_cache_key"),
                "purpose": purpose,
            },
        )
        prompt_cache_key = None
        prompt_cache_retention = None
        if getattr(agent.model_client, "supports_prompt_cache", False):
            prompt_cache_key = prompt_metadata.get("prompt_cache_key")
            prompt_cache_retention = "in_memory"
        model_started_at = time.monotonic()
        try:
            raw, kind, payload = self._call_model(prompt, prompt_cache_key, prompt_cache_retention, purpose)
        except Exception as exc:
            completion_metadata = dict(getattr(agent.model_client, "last_completion_metadata", {}) or {})
            if completion_metadata:
                prompt_metadata.update(completion_metadata)
            agent.last_completion_metadata = completion_metadata
            agent.last_prompt_metadata = prompt_metadata
            self._persist_model_failure(task_state, user_message, exc, run_started_at, prompt_metadata)
            raise
        completion_metadata = dict(getattr(agent.model_client, "last_completion_metadata", {}) or {})
        if completion_metadata:
            prompt_metadata.update(completion_metadata)
        agent.last_completion_metadata = completion_metadata
        agent.last_prompt_metadata = prompt_metadata
        agent.emit_trace(
            task_state,
            "model_parsed",
            {
                "kind": kind,
                "tool_protocol": agent.tool_protocol,
                "prompt_sha256": prompt_sha256,
                "raw_sha256": agent.run_store.write_blob(task_state, agent.redact_text(raw)),
                "completion_metadata": completion_metadata,
                "duration_ms": int((time.monotonic() - model_started_at) * 1000),
                "purpose": purpose,
            },
        )
        return raw, kind, payload

    def _finish_success(self, task_state, user_message, final, run_started_at):
        agent = self.agent
        agent.record({"role": "assistant", "content": final, "created_at": now()})
        task_state.finish_success(final)
        agent.promote_durable_memory(user_message, final)
        checkpoint = agent.create_checkpoint(task_state, user_message, trigger="run_finished")
        agent.run_store.write_task_state(task_state)
        agent.emit_trace(
            task_state,
            "checkpoint_created",
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "trigger": "run_finished",
            },
        )
        agent.emit_trace(
            task_state,
            "run_finished",
            {
                "status": task_state.status,
                "stop_reason": task_state.stop_reason,
                "final_answer": final,
                "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
            },
        )
        agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))
        return final

    def _persist_interrupt(self, task_state, user_message, run_started_at):
        agent = self.agent
        if self._in_flight_tool is not None:
            tool = self._in_flight_tool
            metadata = tool["metadata"]
            result = tool["result"]
            content = result
            if metadata is None:
                metadata = getattr(agent, "interrupted_tool_metadata", None) or _metadata("interrupted", "interrupted")
                result = "interrupted by user"
                content = "error: interrupted by user"
            if agent.last_traced_tool_step != (task_state.run_id, task_state.tool_steps):
                agent.emit_trace(
                    task_state,
                    "tool_executed",
                    {
                        "name": tool["name"],
                        "args": tool["args"],
                        "result": clip(result, 500),
                        "duration_ms": int((time.monotonic() - tool["started_at"]) * 1000),
                        **metadata,
                    },
                )
            history_item = tool["history_item"]
            if history_item is None:
                history_item = {
                    "role": "tool", "name": tool["name"], "args": tool["args"], "content": content,
                    "workspace_changed": bool(metadata.get("workspace_changed")),
                    "side_effects": bool(metadata.get("side_effects")),
                    "created_at": now(),
                }
            if not any(item is history_item for item in agent.session["history"]):
                agent.record(history_item)
            self._in_flight_tool = None
        task_state.stop_interrupted("Interrupted by user before a final answer.")
        agent.run_store.write_task_state(task_state)
        checkpoint = agent.create_checkpoint(task_state, user_message, trigger="interrupted")
        agent.run_store.write_task_state(task_state)
        agent.emit_trace(
            task_state,
            "checkpoint_created",
            {"checkpoint_id": checkpoint["checkpoint_id"], "trigger": "interrupted"},
        )
        agent.emit_trace(
            task_state,
            "run_finished",
            {
                "status": task_state.status,
                "stop_reason": task_state.stop_reason,
                "final_answer": task_state.final_answer,
                "checkpoint_id": checkpoint["checkpoint_id"],
                "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
            },
        )
        agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))

    def run(self, user_message):
        self._in_flight_tool = None
        self.agent.interrupted_tool_metadata = None
        previous = self.agent.current_task_state
        run_started_at = time.monotonic()
        try:
            return self._run(user_message, run_started_at)
        except KeyboardInterrupt:
            task_state = self.agent.current_task_state
            if task_state is not None and task_state is not previous and task_state.status == STATUS_RUNNING:
                try:
                    self._persist_interrupt(task_state, user_message, run_started_at)
                except Exception:
                    # 即使保存失败，也要让调用方收到原来的中断。
                    pass
            raise

    def _run(self, user_message, run_started_at):
        agent = self.agent
        agent.memory.set_task_summary(user_message)
        agent.record({"role": "user", "content": user_message, "created_at": now()})

        task_state = TaskState.create(run_id=agent.new_run_id(), task_id=agent.new_task_id(), user_request=user_message)
        task_state.parent_run_id = agent.parent_run_id
        task_state.resume_status = agent.resume_state.get("status", CHECKPOINT_NONE_STATUS)
        agent.current_task_state = task_state
        agent.current_run_dir = agent.run_store.start_run(task_state)
        agent.emit_trace(
            task_state,
            "run_started",
            {
                "task_id": task_state.task_id,
                "user_request": clip(user_message, 300),
                **({"parent_run_id": task_state.parent_run_id} if task_state.parent_run_id else {}),
            },
        )

        tool_steps = 0
        attempts = 0
        max_attempts = max(agent.max_steps * 3, agent.max_steps + 4)

        # 这是 agent 的主循环，可以按“感知 -> 决策 -> 行动 -> 记录”来理解：
        # 1. 感知：重新组 prompt，把当前状态整理给模型看
        # 2. 决策：让模型返回一个工具调用，或一个最终答案
        # 3. 行动：如果是工具调用，就执行工具
        # 4. 记录：把结果写回 history / task_state / trace / memory
        # 然后进入下一轮，直到停机条件满足
        while tool_steps < agent.max_steps and attempts < max_attempts:
            attempts += 1
            task_state.record_attempt()
            agent.run_store.write_task_state(task_state)
            prompt_started_at = time.monotonic()
            prompt, prompt_metadata = agent._build_prompt_and_metadata(user_message)
            agent.emit_trace(
                task_state,
                "prompt_built",
                {
                    "prompt_metadata": prompt_metadata,
                    "duration_ms": int((time.monotonic() - prompt_started_at) * 1000),
                },
            )
            if prompt_metadata.get("resume_status") == CHECKPOINT_PARTIAL_STALE_STATUS:
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="freshness_mismatch")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "freshness_mismatch",
                    },
                )
            elif prompt_metadata.get("resume_status") == CHECKPOINT_WORKSPACE_MISMATCH_STATUS:
                agent.emit_trace(
                    task_state,
                    "runtime_identity_mismatch",
                    {
                        "fields": list(prompt_metadata.get("runtime_identity_mismatch_fields", [])),
                    },
                )
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="workspace_mismatch")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "workspace_mismatch",
                    },
                )
            if prompt_metadata.get("budget_reductions"):
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="context_reduction")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "context_reduction",
                    },
                )
            raw, kind, payload = self._request_model(
                task_state,
                user_message,
                prompt,
                prompt_metadata,
                run_started_at,
                purpose="action",
            )

            if kind == "tool":
                tool_steps += 1
                name = payload.get("name", "")
                args = payload.get("args", {})
                task_state.record_tool(name)
                tool_started_at = time.monotonic()
                self._in_flight_tool = {
                    "name": name, "args": args, "started_at": tool_started_at,
                    "result": None, "metadata": None, "history_item": None,
                }
                agent.notify("tool_started", agent.redact_artifact({"name": name, "args": args}))
                tool_result = agent.execute_tool(name, args)
                result = tool_result.content
                dropped_metadata = {}
                dropped = payload.get("dropped_tool_calls", 0) if agent.tool_protocol == "native" else 0
                if dropped > 0:
                    dropped_metadata = {"dropped_tool_calls": dropped, "dropped_tool_names": payload["dropped_tool_names"]}
                    result += (
                        f"\n\nnote: your reply contained {dropped} more tool call(s) that were not run; "
                        "bale runs one tool call per turn, call them again one at a time if still needed."
                    )
                metadata = {**tool_result.metadata, **dropped_metadata}
                self._in_flight_tool.update(result=result, metadata=metadata)
                history_item = {
                    "role": "tool",
                    "name": name,
                    "args": args,
                    "content": result,
                    "workspace_changed": bool(metadata.get("workspace_changed")),
                    "side_effects": bool(metadata.get("side_effects")),
                    "created_at": now(),
                }
                self._in_flight_tool["history_item"] = history_item
                agent.record(history_item)
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "tool_executed",
                    {
                        "name": name,
                        "args": args,
                        "result": clip(tool_result.content, 500),
                        "duration_ms": int((time.monotonic() - tool_started_at) * 1000),
                        **metadata,
                    },
                )
                self._in_flight_tool = None
                checkpoint = agent.create_checkpoint(task_state, user_message, trigger="tool_executed")
                agent.run_store.write_task_state(task_state)
                agent.emit_trace(
                    task_state,
                    "checkpoint_created",
                    {
                        "checkpoint_id": checkpoint["checkpoint_id"],
                        "trigger": "tool_executed",
                    },
                )
                continue

            if kind == "retry":
                agent.record({"role": "assistant", "content": payload, "created_at": now()})
                agent.run_store.write_task_state(task_state)
                continue

            final = (payload or raw).strip()
            return self._finish_success(task_state, user_message, final, run_started_at)

        if tool_steps >= agent.max_steps:
            task_state.record_attempt()
            agent.run_store.write_task_state(task_state)
            prompt_started_at = time.monotonic()
            prompt, prompt_metadata = agent._build_prompt_and_metadata(user_message)
            if agent.tool_protocol == "native":
                prompt += (
                    "\n\nRuntime notice: the tool budget is exhausted. No tools are available now. "
                    "Use the evidence already present in the tool history and reply with the final answer."
                )
            else:
                prompt += (
                    "\n\nRuntime notice: the tool budget is exhausted. Do not call another tool. "
                    "Use the evidence already present in the tool history and return exactly one "
                    "non-empty <final>...</final> answer."
                )
            prompt_metadata["finalization"] = True
            agent.emit_trace(
                task_state,
                "prompt_built",
                {
                    "prompt_metadata": prompt_metadata,
                    "duration_ms": int((time.monotonic() - prompt_started_at) * 1000),
                    "purpose": "finalization",
                },
            )
            raw, kind, payload = self._request_model(
                task_state,
                user_message,
                prompt,
                prompt_metadata,
                run_started_at,
                purpose="finalization",
            )
            if kind == "final":
                final = (payload or raw).strip()
                return self._finish_success(task_state, user_message, final, run_started_at)

        if attempts >= max_attempts and tool_steps < agent.max_steps:
            final = "Stopped after too many malformed model responses without a valid tool call or final answer."
            task_state.stop_retry_limit(final)
        else:
            final = "Stopped after reaching the step limit without a final answer."
            task_state.stop_step_limit(final)
        agent.record({"role": "assistant", "content": final, "created_at": now()})
        agent.promote_durable_memory(user_message, final)
        agent.run_store.write_task_state(task_state)
        checkpoint = agent.create_checkpoint(task_state, user_message, trigger=task_state.stop_reason or "run_stopped")
        agent.emit_trace(
            task_state,
            "checkpoint_created",
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "trigger": task_state.stop_reason or "run_stopped",
            },
        )
        agent.emit_trace(
            task_state,
            "run_finished",
            {
                "status": task_state.status,
                "stop_reason": task_state.stop_reason,
                "final_answer": final,
                "run_duration_ms": int((time.monotonic() - run_started_at) * 1000),
            },
        )
        agent.run_store.write_report(task_state, agent.redact_artifact(agent.build_report(task_state)))
        return final
