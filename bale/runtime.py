"""Agent 运行时核心逻辑。

Bale 就是包在模型外面的控制循环：负责组 prompt、解析模型输出、
校验并执行工具、写 trace、更新工作记忆，以及在合适的时候停下来。
"""

import json
import hashlib
import os
import re
import select
import stat
import sys
import time
import uuid
from datetime import datetime
from itertools import chain
from pathlib import Path

from . import checkpoint as checkpointlib
from .features import memory as memorylib
from .features import skills as skillslib
from . import security as securitylib
from .context_manager import ContextManager
from .checkpoint import CHECKPOINT_NONE_STATUS
from .prompt_prefix import build_prompt_prefix, tool_signature
from .run_store import RunStore
from .security import REDACTED_VALUE
from .session_store import SessionStore
from .tool_context import ToolContext
from .tool_executor import ToolExecutor
from . import tool_search as toolsearchlib
from . import tools as toolkit
from .workspace import IGNORED_PATH_NAMES, MAX_HISTORY, WorkspaceContext, clip, now

# text：模型在回复文本里写 <tool>{json}</tool>，runtime 解析；
# native：通过 provider 的 tool calling 接口传工具定义、拿结构化调用。
TOOL_PROTOCOLS = ("text", "native")
# all：所有工具一开始就可见；deferred：外部工具先隐藏，通过 tool_search 检索后才出现。
TOOL_LOADING_MODES = ("all", "deferred")

# 快照额外跳过依赖和工具缓存；dist/build 可能包含源码或需要追踪的构建产物。
SNAPSHOT_SKIP_DIR_NAMES = IGNORED_PATH_NAMES | {"node_modules", ".tox", ".nox", ".mypy_cache", ".gradle"}

# 审批等待上限（秒）。没人应答时按拒绝处理，避免 agent 卡死在 input() 上。
DEFAULT_APPROVAL_TIMEOUT = 120


def read_approval_answer(prompt, timeout):
    """读取一行审批回答；超时返回 None。

    只有交互终端才能用 select 等待超时（Windows 的 stdin 不支持 select），
    其他情况退回普通 input()。
    """
    stdin = sys.stdin
    if timeout and os.name != "nt" and stdin is not None and stdin.isatty():
        print(prompt, end="", flush=True)
        ready, _, _ = select.select([stdin], [], [], timeout)
        if not ready:
            print()
            return None
        return stdin.readline()
    return input(prompt)


DEFAULT_SHELL_ENV_ALLOWLIST = ("HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "PATH", "PWD", "SHELL", "TERM", "TMPDIR", "TMP", "TEMP", "USER")
DEFAULT_FEATURE_FLAGS = {
    "memory": True,
    "relevant_memory": True,
    "context_reduction": True,
    "prompt_cache": True,
}
DURABLE_MEMORY_INTENT_PATTERN = re.compile(r"(?i)\b(capture|remember|save|store|persist|note)\b")
DURABLE_MEMORY_INTENT_ZH_PATTERN = re.compile(r"(记住|保存|记录|沉淀|长期记忆|持久记忆)")
DURABLE_MEMORY_LINE_PATTERNS = (
    ("project-conventions", re.compile(r"(?i)^Project convention:\s*(.+)$")),
    ("key-decisions", re.compile(r"(?i)^Decision:\s*(.+)$")),
    ("dependency-facts", re.compile(r"(?i)^Dependency:\s*(.+)$")),
    ("user-preferences", re.compile(r"(?i)^Preference:\s*(.+)$")),
    ("project-conventions", re.compile(r"^项目约定：\s*(.+)$")),
    ("key-decisions", re.compile(r"^决策：\s*(.+)$")),
    ("dependency-facts", re.compile(r"^依赖：\s*(.+)$")),
    ("user-preferences", re.compile(r"^偏好：\s*(.+)$")),
)
SECRET_SHAPED_TEXT_PATTERN = re.compile(r"(?i)(\b(api[_ -]?key|token|secret|password)\b|sk-[A-Za-z0-9_-]{6,})")

__all__ = ["Bale", "SessionStore"]


class Bale:
    def __init__(
        self,
        model_client,
        workspace,
        session_store,
        session=None,
        run_store=None,
        approval_policy="ask",
        approval_timeout=DEFAULT_APPROVAL_TIMEOUT,
        max_steps=6,
        max_new_tokens=512,
        depth=0,
        max_depth=1,
        read_only=False,
        shell_env_allowlist=None,
        secret_env_names=None,
        feature_flags=None,
        allowed_tools=None,
        tool_protocol="text",
        extra_tools=None,
        tool_loading="all",
        parent_run_id="",
    ):
        self.model_client = model_client
        if tool_loading not in TOOL_LOADING_MODES:
            raise ValueError(f"unknown tool loading mode: {tool_loading}")
        self.tool_loading = tool_loading
        # MCP 等外部工具；每项和内置工具一样带 schema/risky/description/run，另外有 input_schema。
        self.extra_tools = dict(extra_tools or {})
        if tool_protocol not in TOOL_PROTOCOLS:
            raise ValueError(f"unknown tool protocol: {tool_protocol}")
        self.requested_tool_protocol = tool_protocol
        # 原生工具协议需要 provider 支持；不支持时退回文本协议，而不是报错。
        native_ok = bool(getattr(model_client, "supports_native_tools", False))
        self.tool_protocol = "native" if tool_protocol == "native" and native_ok else "text"
        self.workspace = workspace
        self.root = Path(workspace.repo_root)
        self._snapshot_hash_cache = {}
        self.session_store = session_store
        self.approval_policy = approval_policy
        self.approval_timeout = approval_timeout
        self.last_approval_outcome = ""
        self.last_traced_tool_step = None
        # 可选的界面回调 (event, payload)，CLI 用它画运行时间线；为 None 时完全不影响运行。
        self.event_listener = None
        self.max_steps = max_steps
        self.max_new_tokens = max_new_tokens
        self.depth = depth
        self.max_depth = max_depth
        self.read_only = read_only
        self.shell_env_allowlist = tuple(shell_env_allowlist or DEFAULT_SHELL_ENV_ALLOWLIST)
        self.secret_env_names = {str(name).upper() for name in (secret_env_names or ())}
        self.feature_flags = dict(DEFAULT_FEATURE_FLAGS)
        if feature_flags:
            self.feature_flags.update({str(key): bool(value) for key, value in feature_flags.items()})
        self.allowed_tools = self._normalize_allowed_tools(allowed_tools)
        self.run_store = run_store or RunStore(Path(workspace.repo_root) / ".bale" / "runs")
        self.session = session or {
            "id": datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
            "created_at": now(),
            "workspace_root": workspace.repo_root,
            "history": [],
            "memory": memorylib.default_memory_state(),
        }
        self._ensure_session_shape()
        self.memory = memorylib.LayeredMemory(
            self.session.setdefault("memory", memorylib.default_memory_state()),
            workspace_root=self.root,
        )
        self.session["memory"] = self.memory.to_dict()
        self.session.setdefault("activated_tools", [])
        self.skills = skillslib.discover_skills(self.root)
        self.tools = self._apply_tool_allowlist(self.build_tools())
        self.tool_executor = ToolExecutor(self)
        self.prefix_state = self.build_prefix()
        self.prefix = self.prefix_state.text
        self.context_manager = ContextManager(self)
        self.resume_state = self.evaluate_resume_state()
        self.session_path = self.session_store.save(self.session)
        self.current_task_state = None
        self.parent_run_id = parent_run_id
        self.last_delegate_run_id = ""
        self.current_run_dir = None
        self.last_prompt_metadata = {}
        self.last_completion_metadata = {}
        self.last_durable_promotions = []
        self.last_durable_rejections = []
        self.last_durable_superseded = []
        self._last_tool_result_metadata = {}
        self._last_prefix_refresh = {
            "workspace_changed": False,
            "prefix_changed": False,
        }

    @classmethod
    def from_session(cls, model_client, workspace, session_store, session_id, **kwargs):
        return cls(
            model_client=model_client,
            workspace=workspace,
            session_store=session_store,
            session=session_store.load(session_id),
            **kwargs,
        )

    def _ensure_session_shape(self):
        self.session.setdefault("history", [])
        self.session.setdefault("memory", memorylib.default_memory_state())
        checkpoints = self.session.setdefault("checkpoints", {})
        if not isinstance(checkpoints, dict):
            checkpoints = {}
            self.session["checkpoints"] = checkpoints
        checkpoints.setdefault("current_id", "")
        checkpoints.setdefault("items", {})
        runtime_identity = self.session.setdefault("runtime_identity", {})
        if not isinstance(runtime_identity, dict):
            self.session["runtime_identity"] = {}
        resume_state = self.session.setdefault("resume_state", {})
        if not isinstance(resume_state, dict):
            self.session["resume_state"] = {}

    def current_runtime_identity(self):
        return checkpointlib.current_runtime_identity(self)

    def checkpoint_state(self):
        return checkpointlib.checkpoint_state(self)

    def current_checkpoint(self):
        return checkpointlib.current_checkpoint(self)

    def invalidate_stale_memory(self):
        invalidated = self.memory.invalidate_stale_file_summaries()
        self.session["memory"] = self.memory.to_dict()
        return invalidated

    def evaluate_resume_state(self):
        return checkpointlib.evaluate_resume_state(self)

    def render_checkpoint_text(self):
        return checkpointlib.render_checkpoint_text(self)

    @staticmethod
    def remember(bucket, item, limit):
        if not item:
            return
        if item in bucket:
            bucket.remove(item)
        bucket.append(item)
        del bucket[:-limit]

    def build_tools(self):
        tools = toolkit.build_tool_registry(self.tool_context())
        tools.update(self.extra_tools)
        if self.skills:
            tools[skillslib.LOAD_SKILL_NAME] = {
                **skillslib.LOAD_SKILL_SPEC,
                "run": lambda args: skillslib.load_skill(self.skills, args.get("name", "")),
            }
        if self.tool_loading == "deferred" and self.extra_tools:
            tools[toolsearchlib.TOOL_SEARCH_NAME] = {**toolsearchlib.TOOL_SEARCH_SPEC, "run": self.run_tool_search}
        return tools

    def visible_tools(self):
        """这一步模型能看到的工具。deferred 模式下没被检索激活的外部工具不出现。"""
        if self.tool_loading != "deferred":
            return self.tools
        activated = set(self.session.get("activated_tools", []))
        return {name: tool for name, tool in self.tools.items() if name not in self.extra_tools or name in activated}

    def run_tool_search(self, args):
        candidates = {name: self.tools[name] for name in self.extra_tools if name in self.tools}
        matches = toolsearchlib.rank_tools(args.get("query", ""), candidates, int(args.get("limit", toolsearchlib.DEFAULT_SEARCH_LIMIT)))
        if not matches:
            return "no matching tools; try other keywords or use the listed tools"
        activated = self.session["activated_tools"]
        for name in matches:
            if name not in activated:
                activated.append(name)
        # 工具列表变了，prefix 要跟着重建；这一步会让前缀缓存失效一次。
        self._apply_prefix_state(self.build_prefix())
        lines = ["These tools are now callable:"]
        lines.extend(toolsearchlib.describe_tool(name, self.tools[name]) for name in matches)
        return "\n".join(lines)

    @staticmethod
    def _normalize_allowed_tools(allowed_tools):
        if allowed_tools is None:
            return None
        normalized = tuple(str(name).strip() for name in allowed_tools)
        if not normalized or any(not name for name in normalized):
            raise ValueError("allowed_tools must be a non-empty sequence of tool names")
        return normalized

    def _apply_tool_allowlist(self, tools):
        if self.allowed_tools is None:
            return tools
        legal_names = toolkit.legal_tool_names() | set(self.extra_tools) | {
            toolsearchlib.TOOL_SEARCH_NAME,
            skillslib.LOAD_SKILL_NAME,
        }
        unknown = [name for name in self.allowed_tools if name not in legal_names]
        if unknown:
            raise ValueError(f"unknown allowed tool: {', '.join(unknown)}")
        allowed = set(self.allowed_tools)
        return {
            name: tool
            for name, tool in tools.items()
            if name in allowed
        }

    def tool_signature(self):
        return tool_signature(self.tools)

    def build_prefix(self):
        return build_prompt_prefix(
            workspace=self.workspace,
            tools=self.visible_tools(),
            tool_protocol=self.tool_protocol,
            extra_sections=[
                skillslib.render_skill_index(self.skills),
                toolsearchlib.render_deferred_index(self.extra_tools) if self.tool_loading == "deferred" else "",
            ],
        )

    def native_tool_definitions(self):
        definitions = []
        for name, tool in self.visible_tools().items():
            definition = toolkit.tool_json_schema(name, tool)
            if tool["risky"]:
                definition["description"] += " Requires user approval."
            definitions.append(definition)
        return definitions

    def _apply_prefix_state(self, prefix_state):
        self.prefix_state = prefix_state
        self.prefix = prefix_state.text

    def workspace_changed_externally(self):
        # 每次高风险调用前多构建一次工作区事实（几次 git 调用），避免工具执行后的同步吞掉已有的外部改动。
        return WorkspaceContext.build(self.root).fingerprint() != self.workspace.fingerprint()

    def sync_workspace_facts(self):
        # prefix 保留上一轮的指纹，下一轮构建 prompt 时仍能看见变化。
        self.workspace = WorkspaceContext.build(self.root)

    def refresh_prefix(self, force=False):
        previous_hash = getattr(getattr(self, "prefix_state", None), "hash", None)
        previous_workspace_fingerprint = getattr(getattr(self, "prefix_state", None), "workspace_fingerprint", None)

        # 工作区事实相对稳定，所以这里按整体刷新；
        # 只有这些事实真的变化了，才重建完整 prefix。
        self.sync_workspace_facts()
        workspace_changed = force or self.workspace.fingerprint() != previous_workspace_fingerprint

        prefix_state = self.build_prefix() if workspace_changed or force or previous_hash is None else self.prefix_state
        prefix_changed = force or previous_hash != prefix_state.hash
        if prefix_changed:
            self._apply_prefix_state(prefix_state)

        self._last_prefix_refresh = {
            "workspace_changed": workspace_changed,
            "prefix_changed": prefix_changed,
        }
        return dict(self._last_prefix_refresh)

    def memory_text(self):
        return self.memory.render_memory_text()

    def history_text(self):
        history = self.session["history"]
        if not history:
            return "- empty"

        lines = []
        seen_reads = set()
        recent_start = max(0, len(history) - 6)
        for index, item in enumerate(history):
            recent = index >= recent_start
            if item["role"] == "tool" and item["name"] == "read_file" and not recent:
                path = str(item["args"].get("path", ""))
                if path in seen_reads:
                    continue
                seen_reads.add(path)

            if item["role"] == "tool":
                limit = 900 if recent else 180
                lines.append(f"[tool:{item['name']}] {json.dumps(item['args'], sort_keys=True)}")
                lines.append(clip(item["content"], limit))
            else:
                limit = 900 if recent else 220
                lines.append(f"[{item['role']}] {clip(item['content'], limit)}")

        return clip("\n".join(lines), MAX_HISTORY)

    def feature_enabled(self, name):
        return bool(self.feature_flags.get(str(name), False))

    def prompt(self, user_message):
        prompt, _ = self._build_prompt_and_metadata(user_message)
        return prompt

    def record(self, item):
        self.session["history"].append(item)
        self.session_path = self.session_store.save(self.session)

    @staticmethod
    def looks_sensitive_env_name(name):
        return securitylib.looks_sensitive_env_name(name)

    def is_secret_env_name(self, name):
        return securitylib.is_secret_env_name(name, secret_env_names=self.secret_env_names)

    def configured_secret_env_items(self):
        return securitylib.configured_secret_env_items(secret_env_names=self.secret_env_names)

    def detected_secret_env_items(self):
        return securitylib.detected_secret_env_items(secret_env_names=self.secret_env_names)

    def secret_env_summary(self):
        return securitylib.secret_env_summary(secret_env_names=self.secret_env_names)

    def detected_secret_env_summary(self):
        return securitylib.detected_secret_env_summary(secret_env_names=self.secret_env_names)

    def redact_text(self, text):
        return securitylib.redact_text(text, secret_env_names=self.secret_env_names)

    def redact_artifact(self, value, key=None):
        return securitylib.redact_artifact(value, key=key, secret_env_names=self.secret_env_names)

    def shell_env(self):
        return securitylib.shell_env(allowlist=self.shell_env_allowlist, root=self.root)

    def prompt_metadata(self, user_message, prompt):
        _, metadata = self._build_prompt_and_metadata(user_message)
        return metadata

    def _build_prompt_and_metadata(self, user_message):
        refresh = self.refresh_prefix()
        self.resume_state = self.evaluate_resume_state()
        prompt, metadata = self.context_manager.build(user_message)
        # 这里把“这轮 prompt 是怎么拼出来的”连同缓存相关状态一起记下来，
        # 后面 trace/report 才能解释清楚：为什么这一轮 prefix 变了、缓存有没有命中。
        metadata.update(
            {
                "prefix_chars": len(self.prefix),
                "workspace_chars": len(self.workspace.text()),
                "memory_chars": len(self.memory_text()),
                "history_chars": len(self.history_text()),
                "request_chars": len(user_message),
                "tool_count": len(self.tools),
                "tool_protocol": self.tool_protocol,
                "requested_tool_protocol": self.requested_tool_protocol,
                "workspace_docs": len(self.workspace.project_docs),
                "recent_commits": len(self.workspace.recent_commits),
                "prefix_hash": self.prefix_state.hash,
                "prompt_cache_key": self.prefix_state.hash,
                "workspace_fingerprint": self.prefix_state.workspace_fingerprint,
                "tool_signature": self.prefix_state.tool_signature,
                "workspace_changed": refresh["workspace_changed"],
                "prefix_changed": refresh["prefix_changed"],
                "prompt_cache_supported": bool(getattr(self.model_client, "supports_prompt_cache", False)),
                "resume_status": self.resume_state.get("status", CHECKPOINT_NONE_STATUS),
                "stale_summary_invalidations": int(self.resume_state.get("stale_summary_invalidations", 0)),
                "stale_paths": list(self.resume_state.get("stale_paths", [])),
                "runtime_identity_mismatch_fields": list(self.resume_state.get("runtime_identity_mismatch_fields", [])),
            }
        )
        metadata.update(self.detected_secret_env_summary())
        return prompt, metadata

    def emit_trace(self, task_state, event, payload=None):
        payload = self.redact_artifact(payload or {})
        payload["event"] = event
        payload["created_at"] = now()
        # trace 是运行中的逐事件时间线，适合回答“这一轮 agent 到底做了什么”。
        self.run_store.append_trace(task_state, payload)
        if event == "tool_executed":
            self.last_traced_tool_step = (task_state.run_id, task_state.tool_steps)
        self.notify(event, payload)
        return payload

    def notify(self, event, payload=None):
        """把事件转给界面回调。界面出错只能丢掉，不能把 agent 的运行带崩。"""
        listener = self.event_listener
        if listener is None:
            return
        try:
            listener(event, payload or {})
        except Exception:  # noqa: BLE001, S110 - 界面问题不能影响 agent 运行
            pass

    def _snapshot_files(self, skip_dirs):
        for directory, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [name for name in dirnames if name not in skip_dirs]
            for name in filenames:
                if name not in IGNORED_PATH_NAMES:
                    yield Path(directory) / name

    def capture_workspace_snapshot(self, extra_paths=(), include_skipped_dirs=False):
        snapshot = {}
        skip_dirs = IGNORED_PATH_NAMES if include_skipped_dirs else SNAPSHOT_SKIP_DIR_NAMES
        # 本次没遍历的目录沿用旧缓存，显式检查的路径则按本次结果更新。
        next_cache = {
            path: entry for path, entry in self._snapshot_hash_cache.items()
            if not skip_dirs.isdisjoint(path.split("/")[:-1])
        }
        for path in chain(self._snapshot_files(skip_dirs), (self.root / p for p in extra_paths)):
            relpath = path.relative_to(self.root).as_posix()
            if relpath in snapshot:
                continue
            next_cache.pop(relpath, None)
            try:
                info = path.stat()
                if not stat.S_ISREG(info.st_mode):
                    continue
                stat_key = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
                cached = self._snapshot_hash_cache.get(relpath)
                # mtime 可被回拨；低精度时间戳下等长覆写可能不改变 stat，故 mtime 和 ctime 都须早于安全窗口。
                last_change_ns = max(info.st_mtime_ns, info.st_ctime_ns)
                if cached and cached[0] == stat_key and last_change_ns < cached[2] - 2_000_000_000:
                    entry = cached
                else:
                    hashed_at_ns = time.time_ns()
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                    entry = (stat_key, digest, hashed_at_ns)
            except OSError:
                continue
            next_cache[relpath] = entry
            snapshot[relpath] = entry[1]
        self._snapshot_hash_cache = next_cache
        return snapshot

    @staticmethod
    def diff_workspace_snapshots(before, after):
        changed_paths = []
        summaries = []
        all_paths = sorted(set(before) | set(after))
        for path in all_paths:
            if before.get(path) == after.get(path):
                continue
            changed_paths.append(path)
            if path not in before:
                summaries.append(f"created:{path}")
            elif path not in after:
                summaries.append(f"deleted:{path}")
            else:
                summaries.append(f"modified:{path}")
        return changed_paths, summaries

    def create_checkpoint(self, task_state, user_message, trigger):
        return checkpointlib.create_checkpoint(self, task_state, user_message, trigger)

    def infer_next_step(self, task_state):
        return checkpointlib.infer_next_step(task_state)

    def update_memory_after_tool(self, name, args, result):
        """把少量高价值工具结果沉淀到 working memory。

        为什么存在：
        并不是每个工具结果都值得长期带进下一轮 prompt。完整结果已经进了
        `history`，这里只挑少量“下一轮大概率还会用到”的事实做提纯，
        例如最近读写过哪些文件、某个文件读出来的短摘要。

        输入 / 输出：
        - 输入：工具名 `name`、参数 `args`、执行结果 `result`
        - 输出：无显式返回值，副作用是更新 `self.memory`

        在 agent 链路里的位置：
        它发生在 `run_tool()` 真正执行完工具之后、下一轮 prompt 组装之前。
        也就是说：工具结果先进入完整历史，再由这个函数择优沉淀成轻量记忆。
        """
        if not self.feature_enabled("memory"):
            return
        path = args.get("path")
        if not path:
            return

        canonical_path = self.memory.canonical_path(path)
        # 不是所有工具结果都进入工作记忆。
        # 读文件会生成摘要；写文件/patch 会让旧摘要失效，因为它们可能过期了。
        if name in {"read_file", "write_file", "patch_file"}:
            self.memory.remember_file(canonical_path)
        if name == "read_file":
            summary = memorylib.summarize_read_result(result)
            self.memory.set_file_summary(canonical_path, summary)
            self.memory.append_note(summary, tags=(canonical_path,), source=canonical_path)
        elif name in {"write_file", "patch_file"}:
            self.memory.invalidate_file_summary(canonical_path)

    def note_tool(self, name, args, result):
        self.update_memory_after_tool(name, args, result)

    def record_process_note_for_tool(self, name, metadata):
        status = str(metadata.get("tool_status", "")).strip()
        if status not in {"partial_success", "error", "rejected"}:
            return
        affected_paths = [str(path).strip() for path in metadata.get("affected_paths", []) if str(path).strip()]
        path_text = ", ".join(affected_paths) or "workspace"
        if status == "partial_success":
            text = f"{name} partial_success on {path_text}; inspect diff before retry"
        elif status == "error":
            text = f"{name} error on {path_text}; check the failure before retry"
        else:
            text = f"{name} rejected; choose a different action before retry"
        tags = ["process", status, *affected_paths]
        self.memory.append_note(text, tags=tuple(tags), source=name, kind="process")
        self.session["memory"] = self.memory.to_dict()

    def reject_durable_reason(self, note_text):
        text = str(note_text or "").strip()
        lowered = text.lower()
        if not text:
            return "empty"
        if REDACTED_VALUE in text or SECRET_SHAPED_TEXT_PATTERN.search(text):
            return "secret_shaped"
        checkpoint_like_prefixes = (
            "current goal",
            "current blocker",
            "next step",
            "current phase",
            "key files",
            "freshness",
            "当前目标",
            "当前卡点",
            "下一步",
            "当前阶段",
            "关键文件",
            "已完成",
            "已排除",
        )
        if any(lowered.startswith(prefix) for prefix in checkpoint_like_prefixes):
            return "transient_task_state"
        if re.search(r"(?i)\b(stdout|stderr|traceback|exit_code)\b", text) or len(text) > 220:
            return "noisy_output"
        return ""

    def extract_durable_promotions(self, user_message, final_answer):
        user_text = str(user_message or "")
        if not (DURABLE_MEMORY_INTENT_PATTERN.search(user_text) or DURABLE_MEMORY_INTENT_ZH_PATTERN.search(user_text)):
            return [], []
        promotions = []
        rejections = []
        for line in str(final_answer or "").splitlines():
            text = line.strip()
            if not text or REDACTED_VALUE in text:
                continue
            for topic, pattern in DURABLE_MEMORY_LINE_PATTERNS:
                match = pattern.match(text)
                if not match:
                    continue
                note_text = match.group(1).strip()
                if note_text:
                    reason = self.reject_durable_reason(note_text)
                    if reason:
                        rejections.append(f"{topic}:{reason}")
                        break
                    promotions.append((topic, note_text))
                break
        return promotions, rejections

    def promote_durable_memory(self, user_message, final_answer):
        # 意图检查只认真正的用户输入：子 agent 的 user_message 是父模型写的 task，只读运行和关掉记忆的运行也不写长期记忆。
        if self.depth > 0 or self.read_only or not self.feature_enabled("memory"):
            promoted, rejections, superseded = [], [], []
        else:
            promotions, rejections = self.extract_durable_promotions(user_message, final_answer)
            promoted, superseded = self.memory.promote_durable(promotions)
            self.session["memory"] = self.memory.to_dict()
        self.last_durable_promotions = promoted
        self.last_durable_rejections = rejections
        self.last_durable_superseded = superseded
        return promoted, rejections, superseded

    def ask(self, user_message):
        from .agent_loop import AgentLoop

        return AgentLoop(self).run(user_message)

    def execute_tool(self, name, args):
        result = self.tool_executor.execute(name, args)
        self._last_tool_result_metadata = dict(result.metadata)
        return result

    def run_tool(self, name, args):
        """执行一次工具调用，并在执行前后套上完整护栏。

        为什么存在：
        在 agent 系统里，真正危险的不是“模型会不会想调用工具”，而是
        “平台有没有在执行前把边界守住”。这个函数就是工具层的总闸口：
        所有工具调用都必须先经过它，不能让模型直接碰到底层函数。

        输入 / 输出：
        - 输入：工具名 `name`，参数字典 `args`
        - 输出：字符串结果。无论是成功结果还是错误信息，都会统一返回文本，
          这样模型下一轮都能继续消费这份反馈。

        在 agent 链路里的位置：
        它位于 `ask()` 的“模型决定要调用工具”之后，是控制循环里真正把模型
        意图落到外部世界的一步。因此这里串起了几乎所有安全与可控设计：
        工具是否存在、参数是否合法、是否重复、是否需要审批、执行结果是否裁剪、
        是否需要回写记忆。
        """
        return self.execute_tool(name, args).content

    def repeated_tool_call(self, name, args):
        def normalized(args):
            if not isinstance(args, dict) or "path" not in args:
                return args
            try:
                path = self.path(args["path"]).relative_to(self.root).as_posix()
            except (OSError, RuntimeError, TypeError, ValueError):
                return args
            return {**args, "path": path}

        # 「同样的调用、同样的世界」：只统计本次请求中（新的 user 消息就是新信息）、最近一次
        # 工作区变化之后的相同调用，中间穿插只读调用也算（A,B,A,B,A 第 5 次拦）。
        # 快照看不到 .git、.venv 等目录，所以别的已执行写类调用（git commit、pip install）也算世界变了。
        # 相同的写类调用仍计入次数；上下文压缩可能裁掉先前的结果，所以第三次才拦截。
        target = normalized(args)
        matches = 0
        for item in reversed(self.session["history"]):
            if item.get("workspace_changed") or item.get("role") == "user":
                break
            if item["role"] != "tool":
                continue
            if item["name"] == name and normalized(item["args"]) == target:
                matches += 1
                if matches == 2:
                    return True
            elif item.get("side_effects"):
                break
        return False

    @staticmethod
    def new_task_id():
        return "task_" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]

    @staticmethod
    def new_run_id():
        return "run_" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]

    def build_report(self, task_state):
        # report 是一次运行的最终摘要；
        # 和 trace 的区别在于，trace 关注过程，report 关注结果与关键指标。
        return {
            "run_id": task_state.run_id,
            "parent_run_id": task_state.parent_run_id,
            "task_id": task_state.task_id,
            "status": task_state.status,
            "stop_reason": task_state.stop_reason,
            "final_answer": task_state.final_answer,
            "tool_steps": task_state.tool_steps,
            "attempts": task_state.attempts,
            "checkpoint_id": task_state.checkpoint_id,
            "resume_status": task_state.resume_status,
            "task_state": task_state.to_dict(),
            "prompt_metadata": self.last_prompt_metadata,
            "durable_promotions": list(self.last_durable_promotions),
            "durable_rejections": list(self.last_durable_rejections),
            "durable_superseded": list(self.last_durable_superseded),
            "redacted_env": self.detected_secret_env_summary(),
        }

    def tool_example(self, name):
        return toolkit.tool_example(name)

    def validate_tool(self, name, args):
        """把通用工具校验和 runtime 级额外约束串起来。"""
        if name in self.extra_tools:
            toolkit.validate_against_schema(self.extra_tools[name].get("input_schema") or {}, args)
            return
        if name in (toolsearchlib.TOOL_SEARCH_NAME, skillslib.LOAD_SKILL_NAME):
            field = "query" if name == toolsearchlib.TOOL_SEARCH_NAME else "name"
            if not str((args or {}).get(field, "")).strip():
                raise ValueError(f"{field} must not be empty")
            return
        toolkit.validate_tool(self.tool_context(), name, args)

    def tool_context(self):
        return ToolContext(
            root=self.root,
            path_resolver=self.path,
            shell_env_provider=self.shell_env,
            depth=self.depth,
            max_depth=self.max_depth,
            spawn_delegate=self.spawn_delegate,
        )

    def spawn_delegate(self, args):
        task = str(args.get("task", "")).strip()
        child = Bale(
            model_client=self.model_client,
            workspace=self.workspace,
            session_store=self.session_store,
            run_store=self.run_store,
            parent_run_id=self.current_task_state.run_id if self.current_task_state else "",
            approval_policy="never",
            max_steps=int(args.get("max_steps", 3)),
            max_new_tokens=self.max_new_tokens,
            depth=self.depth + 1,
            max_depth=self.max_depth,
            read_only=True,
            secret_env_names=self.secret_env_names,
            shell_env_allowlist=self.shell_env_allowlist,
            tool_protocol=self.requested_tool_protocol,
            extra_tools=self.extra_tools,
            tool_loading=self.tool_loading,
        )
        # 委派的目标是“调查”，不是“放权执行”。
        # 子 agent 以只读方式运行、步数更少，最后只把结论文本返回给父 agent。
        child.session["memory"]["task"] = task
        child.session["memory"]["notes"] = [clip(self.history_text(), 300)]
        try:
            return "delegate_result:\n" + child.ask(task)
        finally:
            self.last_delegate_run_id = child.current_task_state.run_id if child.current_task_state else ""

    def tool_list_files(self, args):
        return toolkit.tool_list_files(self.tool_context(), args)

    def tool_read_file(self, args):
        return toolkit.tool_read_file(self.tool_context(), args)

    def tool_search(self, args):
        return toolkit.tool_search(self.tool_context(), args)

    def tool_run_shell(self, args):
        return toolkit.tool_run_shell(self.tool_context(), args)

    def tool_write_file(self, args):
        return toolkit.tool_write_file(self.tool_context(), args)

    def tool_patch_file(self, args):
        return toolkit.tool_patch_file(self.tool_context(), args)

    def tool_delegate(self, args):
        return toolkit.tool_delegate(self.tool_context(), args)

    def approve(self, name, args):
        self.last_approval_outcome = ""
        if self.read_only:
            return False
        if self.approval_policy == "auto":
            return True
        if self.approval_policy == "never":
            return False
        prompt = f"approve {name} {json.dumps(args, ensure_ascii=True)}? [y/N] "
        self.notify("approval_requested", {"name": name})
        try:
            answer = read_approval_answer(prompt, self.approval_timeout)
        except EOFError:
            return False
        if answer is None:
            self.last_approval_outcome = "timeout"
            return False
        return answer.strip().lower() in {"y", "yes"}

    @staticmethod
    def parse(raw):
        """把模型原始输出解析成 runtime 可执行的动作或最终答案。

        为什么存在：
        模型输出首先是自然语言文本，而 runtime 需要的是结构化决策：
        “这是工具调用”还是“这是最终答案”。如果没有这层解析，后面的工具校验、
        审批和执行链路就没法可靠工作。

        输入 / 输出：
        - 输入：模型返回的原始文本 `raw`
        - 输出：`(kind, payload)`，其中 `kind` 可能是 `tool`、`final`、`retry`

        在 agent 链路里的位置：
        它位于 `model_client.complete()` 之后、`run_tool()` 之前，是模型输出
        进入平台控制流的第一道结构化关口。
        """
        raw = str(raw)
        # 这里支持两种工具格式：
        # 1. <tool>...</tool> 里包 JSON，适合简短调用
        # 2. XML 风格属性/子标签，适合写文件这类多行内容
        if "<tool>" in raw and ("<final>" not in raw or raw.find("<tool>") < raw.find("<final>")):
            body = Bale.extract(raw, "tool")
            try:
                payload = json.loads(body)
            except Exception:
                return "retry", Bale.retry_notice("model returned malformed tool JSON")
            if not isinstance(payload, dict):
                return "retry", Bale.retry_notice("tool payload must be a JSON object")
            if not str(payload.get("name", "")).strip():
                return "retry", Bale.retry_notice("tool payload is missing a tool name")
            args = payload.get("args", {})
            if args is None:
                payload["args"] = {}
            elif not isinstance(args, dict):
                return "retry", Bale.retry_notice()
            return "tool", payload
        if "<tool" in raw and ("<final>" not in raw or raw.find("<tool") < raw.find("<final>")):
            payload = Bale.parse_xml_tool(raw)
            if payload is not None:
                return "tool", payload
            return "retry", Bale.retry_notice()
        if "<final>" in raw:
            final = Bale.extract(raw, "final").strip()
            if final:
                return "final", final
            return "retry", Bale.retry_notice("model returned an empty <final> answer")
        raw = raw.strip()
        if Bale.looks_like_foreign_tool_call(raw):
            return "retry", Bale.retry_notice("model used a tool-call format bale does not read")
        if raw:
            return "final", raw
        return "retry", Bale.retry_notice("model returned an empty response")

    # 模型自带的工具调用标记（例如 DeepSeek 的 DSML，竖线是全角的「｜」；<function_calls>、<tool_call>）。
    # 文本协议下它们不是 <tool> 也不是 <final>，以前会被当成最终答案，任务提前结束、
    # 还不算格式错误。真实模型评测的难题集上，文本协议 24 次里有 16 次是这样失败的。
    FOREIGN_TOOL_CALL = re.compile(r"[|｜]\s*DSML\s*[|｜]|<\s*function_calls\b|<\s*tool_call\b|<\s*invoke\s+name=", re.I)

    @staticmethod
    def looks_like_foreign_tool_call(text):
        return bool(Bale.FOREIGN_TOOL_CALL.search(text))

    @staticmethod
    def parse_native(turn):
        """解析原生 tool calling 的一轮回复：结构化工具调用优先，其次是文本。

        模型偶尔会无视 tools 字段、仍在文本里写 <tool> 标签，这时退回文本解析，
        也就是协议层面的降级。
        """
        tool_calls = list(turn.get("tool_calls") or [])
        text = str(turn.get("text") or "")
        if tool_calls:
            call = tool_calls[0]
            name = str(call.get("name", "")).strip()
            args = call.get("args")
            if not name:
                return "retry", Bale.native_retry_notice("tool call is missing a tool name")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return "retry", Bale.native_retry_notice("tool arguments must be a JSON object")
            payload = {"name": name, "args": args}
            # 一轮只执行一个工具调用（步数、审批、快照、checkpoint 都按单次调用算），多出来的不执行，但要告诉模型并记进 trace。
            if len(tool_calls) > 1:
                payload["dropped_tool_calls"] = len(tool_calls) - 1
                payload["dropped_tool_names"] = [
                    extra["name"] for extra in tool_calls[1:] if isinstance(extra, dict) and extra.get("name")
                ]
            return "tool", payload
        if "<tool" in text:
            return Bale.parse(text)
        text = text.strip()
        if "<final>" not in text and Bale.looks_like_foreign_tool_call(text):
            return "retry", Bale.native_retry_notice("tool call was written as text instead of using the attached tools")
        if text:
            return "final", Bale.extract(text, "final").strip() if "<final>" in text else text
        return "retry", Bale.native_retry_notice("model returned an empty response")

    @staticmethod
    def native_retry_notice(problem):
        return f"Runtime notice: {problem}. Call one of the attached tools, or reply with the final answer as plain text."

    @staticmethod
    def retry_notice(problem=None):
        prefix = "Runtime notice"
        if problem:
            prefix += f": {problem}"
        else:
            prefix += ": model returned malformed tool output"
        return (
            f"{prefix}. Reply with a valid <tool> call or a non-empty <final> answer. "
            'For multi-line files, prefer <tool name="write_file" path="file.py"><content>...</content></tool>.'
        )

    @staticmethod
    def parse_xml_tool(raw):
        match = re.search(r"<tool(?P<attrs>[^>]*)>(?P<body>.*?)</tool>", raw, re.S)
        if not match:
            return None
        attrs = Bale.parse_attrs(match.group("attrs"))
        name = str(attrs.pop("name", "")).strip()
        if not name:
            return None

        body = match.group("body")
        args = dict(attrs)
        for key in ("content", "old_text", "new_text", "command", "task", "pattern", "path"):
            if f"<{key}>" in body:
                args[key] = Bale.extract_raw(body, key)

        body_text = body.strip("\n")
        if name == "write_file" and "content" not in args and body_text:
            args["content"] = body_text
        if name == "delegate" and "task" not in args and body_text:
            args["task"] = body_text.strip()
        return {"name": name, "args": args}

    @staticmethod
    def parse_attrs(text):
        attrs = {}
        for match in re.finditer(r"""([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""", text):
            attrs[match.group(1)] = match.group(2) if match.group(2) is not None else match.group(3)
        return attrs

    @staticmethod
    def extract(text, tag):
        start_tag = f"<{tag}>"
        end_tag = f"</{tag}>"
        start = text.find(start_tag)
        if start == -1:
            return text
        start += len(start_tag)
        end = text.find(end_tag, start)
        if end == -1:
            return text[start:].strip()
        return text[start:end].strip()

    @staticmethod
    def extract_raw(text, tag):
        start_tag = f"<{tag}>"
        end_tag = f"</{tag}>"
        start = text.find(start_tag)
        if start == -1:
            return text
        start += len(start_tag)
        end = text.find(end_tag, start)
        if end == -1:
            return text[start:]
        return text[start:end]

    def reset(self):
        self.session["history"] = []
        self.session["memory"].clear()
        self.session["memory"].update(memorylib.default_memory_state())
        self.memory = memorylib.LayeredMemory(self.session["memory"], workspace_root=self.root)
        self.session_store.save(self.session)

    def path(self, raw_path):
        path = Path(raw_path)
        path = path if path.is_absolute() else self.root / path
        resolved = path.resolve()
        # 所有文件类工具都被锚定在 workspace root 之下。
        # 这样既能防住 "../" 逃逸，也能防住符号链接解析后跳出仓库。
        if os.path.commonpath([str(self.root), str(resolved)]) != str(self.root):
            raise ValueError(f"path escapes workspace: {raw_path}")
        return resolved
