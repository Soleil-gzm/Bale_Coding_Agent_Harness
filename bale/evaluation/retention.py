"""不调模型就能测的上下文指标：压缩后关键事实还在不在 prompt 里。

压缩率只说明 prompt 变短了多少，回答不了"压掉的是不是有用的"。这里用
真实的工具执行（脚本假模型发起 read_file，工具真的读文件）构造长会话，
每个文件里放两条事实：一条在文件开头，一条在文件末尾。然后对一条新请求
组 prompt，检查每条事实是否还在。

记忆召回同理：先读一个含事实的文件，中间插入若干无关读取，把那次读取挤出
最近窗口，再问 follow-up，看事实出现在 prompt 的哪一段（记忆段还是对话历史），
以及关掉记忆后还在不在。

这些数字只依赖 harness 的确定性行为，可以直接写成"在合成长会话上"的结论；
真实模型会不会因此少读文件，要用 run_recall_experiment 的真实模型模式另测。
"""

import json
import tempfile
from pathlib import Path

from ..providers.clients import FakeModelClient
from ..runtime import Bale
from ..session_store import SessionStore
from ..workspace import WorkspaceContext
from .metrics import MEMORY_EXPERIMENT_TASKS, _bootstrap_prompt, _followup_prompt

FILLER_LINE = "filler line that only exists to make this file long enough to be clipped"


def _agent(root, outputs):
    return Bale(
        model_client=FakeModelClient(list(outputs)),
        workspace=WorkspaceContext.build(root),
        session_store=SessionStore(Path(root) / ".bale" / "sessions"),
        approval_policy="auto",
        max_steps=len(outputs) + 1,
    )


def _read(path):
    return '<tool>{"name":"read_file","args":{"path":"' + path + '","start":1,"end":200}}</tool>'


def _sections(agent, prompt):
    """把 prompt 去掉 prefix 后分成记忆段（memory + relevant memory）和对话历史。"""
    body = prompt[len(agent.context_manager.last_prefix_text):] if prompt.startswith(agent.context_manager.last_prefix_text) else prompt
    memory_part, _, transcript = body.partition("\nTranscript:")
    return memory_part.lower(), transcript.lower()


def run_context_retention(file_counts=(4, 8, 16), filler_lines=40):
    rows = []
    for count in file_counts:
        with tempfile.TemporaryDirectory(prefix="bale-retention-") as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("demo\n", encoding="utf-8")
            facts = []
            for index in range(count):
                head = f"head-fact-{index:02d} port is {8000 + index}"
                tail = f"tail-fact-{index:02d} owner is team-{index}"
                body = [head] + [FILLER_LINE] * filler_lines + [tail]
                (root / f"file{index:02d}.txt").write_text("\n".join(body) + "\n", encoding="utf-8")
                facts.append((index, head, tail))
            outputs = [_read(f"file{index:02d}.txt") for index in range(count)] + ["<final>read everything</final>"]
            agent = _agent(root, outputs)
            agent.ask("Read every file in this repo.")

            request = "Summarize what each file told us."
            prompt, metadata = agent._build_prompt_and_metadata(request)
            agent.feature_flags["context_reduction"] = False
            raw_prompt, _ = agent._build_prompt_and_metadata(request)
            agent.feature_flags["context_reduction"] = True

            lowered = prompt.lower()
            # 历史是：1 条用户请求、count 条读取结果、1 条最终回答；第 i 个文件的读取在第 i+1 条。
            # ContextManager 对最近 6 条历史按 900 字符原样保留，更早的会被摘要或丢弃。
            recent_window = 6
            recent_files = {index for index in range(count) if index + 1 >= count + 2 - recent_window}
            for index, head, tail in facts:
                rows.append(
                    {
                        "files": count,
                        "file": index,
                        "recent": index in recent_files,
                        "head_kept": head.lower() in lowered,
                        "tail_kept": tail.lower() in lowered,
                    }
                )
            rows.append(
                {
                    "files": count,
                    "summary_row": True,
                    "prompt_chars": len(prompt),
                    "raw_prompt_chars": len(raw_prompt),
                    "compression_ratio": round(1 - len(prompt) / len(raw_prompt), 4) if raw_prompt else 0.0,
                    "budget_reductions": len(metadata.get("budget_reductions", [])),
                }
            )
    return {"rows": rows, "summary": _summarize_retention(rows)}


def _rate(items, key):
    items = list(items)
    return round(sum(1 for item in items if item[key]) / len(items), 4) if items else None


def _summarize_retention(rows):
    summary = []
    for count in sorted({row["files"] for row in rows}):
        fact_rows = [row for row in rows if row["files"] == count and not row.get("summary_row")]
        size_row = next(row for row in rows if row["files"] == count and row.get("summary_row"))
        older = [row for row in fact_rows if not row["recent"]]
        summary.append(
            {
                "files": count,
                "compression_ratio": size_row["compression_ratio"],
                "prompt_chars": size_row["prompt_chars"],
                "raw_prompt_chars": size_row["raw_prompt_chars"],
                "head_fact_retention": _rate(fact_rows, "head_kept"),
                "tail_fact_retention": _rate(fact_rows, "tail_kept"),
                "older_head_retention": _rate(older, "head_kept"),
                "older_tail_retention": _rate(older, "tail_kept"),
            }
        )
    return summary


def run_recall_experiment(gaps=(0, 6), model_client_factory=None, tasks=MEMORY_EXPERIMENT_TASKS):
    """记忆召回：follow-up 需要的事实在 prompt 的哪一段。

    gap 是读取事实文件之后、提问之前插入的无关读取次数，用来把那次读取挤出最近窗口。
    给了 model_client_factory 时，follow-up 用真实模型回答，并统计它又读了几次文件。
    """
    rows = []
    for task in tasks:
        for gap in gaps:
            for variant in ("memory_on", "memory_off"):
                with tempfile.TemporaryDirectory(prefix="bale-recall-") as tmp:
                    root = Path(tmp)
                    (root / "README.md").write_text("demo\n", encoding="utf-8")
                    (root / task["filename"]).write_text(task["fact"] + "\n", encoding="utf-8")
                    for index in range(gap):
                        (root / f"other{index:02d}.txt").write_text("\n".join([FILLER_LINE] * 30) + "\n", encoding="utf-8")
                    outputs = [_read(task["filename"])] + [_read(f"other{index:02d}.txt") for index in range(gap)] + ["<final>Done.</final>"]
                    agent = _agent(root, outputs)
                    agent.ask(_bootstrap_prompt(task))
                    if variant == "memory_off":
                        agent.feature_flags["memory"] = False
                        agent.feature_flags["relevant_memory"] = False

                    question = _followup_prompt(task)
                    # 判定用模型真正收到的 prompt（从 blob 取），不用提问前另外组一次的：
                    # 提问会先把问题记进历史，最近窗口随之移动，两份 prompt 不一定一样。
                    agent.model_client = model_client_factory(task=task) if model_client_factory else FakeModelClient(["<final>ok</final>"])
                    agent.max_steps = 4
                    history_before = len(agent.session["history"])
                    try:
                        answer = agent.ask(question)
                    except RuntimeError as exc:
                        answer = f"error: {exc}"
                    prompt = _first_prompt(agent)
                    memory_part, transcript = _sections(agent, prompt)
                    fact = task["fact"].lower()
                    # README.md 会进工作区摘要，事实可能直接出现在 prefix 里。
                    in_prefix = fact in agent.context_manager.last_prefix_text.lower()
                    row = {
                        "task": task["id"],
                        "category": task["category"],
                        "gap": gap,
                        "variant": variant,
                        "fact_in_memory": fact in memory_part,
                        "fact_in_transcript": fact in transcript,
                        "fact_in_prefix": in_prefix,
                        "fact_in_prompt": fact in prompt.lower(),
                    }
                    if model_client_factory is not None:
                        tool_items = [item for item in agent.session["history"][history_before:] if item["role"] == "tool"]
                        # 模型也可能用 search 或 run_shell cat 去看文件，按参数里有没有这个文件名来算。
                        row["followup_reads"] = sum(1 for item in tool_items if task["filename"] in json.dumps(item.get("args", {})))
                        row["followup_tool_calls"] = len(tool_items)
                        row["answer_has_fact"] = fact in str(answer).lower()
                    rows.append(row)
    return {"rows": rows, "summary": _summarize_recall(rows)}


def _first_prompt(agent):
    run_id = agent.current_task_state.run_id
    events = [json.loads(line) for line in agent.run_store.trace_path(run_id).read_text(encoding="utf-8").splitlines() if line.strip()]
    digest = next(event["prompt_sha256"] for event in events if event.get("event") == "model_requested")
    return agent.run_store.load_blob(run_id, digest)


def _summarize_recall(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row["variant"], row["gap"]), []).append(row)
    summary = []
    for (variant, gap), items in sorted(groups.items()):
        entry = {
            "variant": variant,
            "gap": gap,
            "runs": len(items),
            "fact_in_memory_rate": _rate(items, "fact_in_memory"),
            "fact_in_transcript_rate": _rate(items, "fact_in_transcript"),
            "fact_in_prefix_rate": _rate(items, "fact_in_prefix"),
            "fact_in_prompt_rate": _rate(items, "fact_in_prompt"),
        }
        if "followup_reads" in items[0]:
            entry["followup_reads"] = sum(item["followup_reads"] for item in items)
            entry["followup_tool_calls"] = sum(item["followup_tool_calls"] for item in items)
            entry["answer_has_fact_rate"] = _rate(items, "answer_has_fact")
        summary.append(entry)
    return summary


def _pct(value):
    return "n/a" if value is None else f"{value * 100:.0f}%"


def render_retention_markdown(context=None, recall=None):
    lines = []
    if context:
        lines += [
            "Context compression vs key-fact retention (synthetic long sessions):",
            "",
            "| files read | raw chars | prompt chars | compression | head facts kept | tail facts kept | older head kept | older tail kept |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for row in context["summary"]:
            lines.append(
                f"| {row['files']} | {row['raw_prompt_chars']} | {row['prompt_chars']} | {_pct(row['compression_ratio'])} | "
                f"{_pct(row['head_fact_retention'])} | {_pct(row['tail_fact_retention'])} | "
                f"{_pct(row['older_head_retention'])} | {_pct(row['older_tail_retention'])} |"
            )
    if recall:
        if lines:
            lines.append("")
        has_model = "followup_reads" in recall["summary"][0]
        header = "| variant | gap | runs | fact in memory | fact in transcript | fact in prefix | fact anywhere |"
        divider = "|---|---|---|---|---|---|---|"
        if has_model:
            header += " follow-up reads of the file | follow-up tool calls | answer correct |"
            divider += "---|---|---|"
        lines += ["Memory recall for follow-up questions:", "", header, divider]
        for row in recall["summary"]:
            line = (
                f"| {row['variant']} | {row['gap']} | {row['runs']} | {_pct(row['fact_in_memory_rate'])} | "
                f"{_pct(row['fact_in_transcript_rate'])} | {_pct(row['fact_in_prefix_rate'])} | {_pct(row['fact_in_prompt_rate'])} |"
            )
            if has_model:
                line += f" {row['followup_reads']} | {row['followup_tool_calls']} | {_pct(row['answer_has_fact_rate'])} |"
            lines.append(line)
    return "\n".join(lines)


def dump(result, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
