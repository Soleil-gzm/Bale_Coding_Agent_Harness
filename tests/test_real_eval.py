import json
import shutil
import subprocess
from pathlib import Path

import pytest

from bale import FakeModelClient
from bale.evaluation.real_eval import (
    attribute_failure,
    load_trace,
    render_real_eval_markdown,
    run_real_eval,
    trace_metrics,
)
from bale.shell import normalize_verifier_command

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_TASKS = REPO_ROOT / "benchmarks" / "real_tasks.json"
HARD_TASKS = REPO_ROOT / "benchmarks" / "hard_tasks.json"

# 每道真实任务的参考解：证明题目可解、verifier 判得对。
REFERENCE_SOLUTIONS = {
    "fix_off_by_one": {"ranges.py": ("in range(start, end):", "in range(start, end + 1):")},
    "fix_binary_search": {"search.py": ("while low < high:", "while low <= high:")},
    "implement_slugify": {
        "text_utils.py": (
            "    raise NotImplementedError",
            "    import re\n    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')",
        )
    },
    "config_default_and_docs": {
        "settings.py": ("= 10", "= 30"),
        "README.md": ("10 seconds", "30 seconds"),
    },
    "rename_function": {
        "users.py": ("get_usr", "get_user"),
        "report.py": ("get_usr", "get_user"),
    },
    "blank_json_config": {
        "loader.py": ("    return json.loads(text)", "    if not text.strip():\n        return {}\n    return json.loads(text)")
    },
    "key_error_from_traceback": {"greet.py": ('profile["name"]', 'profile.get("name", "friend")')},
    "readme_install_section": {"README.md": ("## Usage", "## Install\n\n    pip install tinycalc\n\n## Usage")},
    "write_unit_tests": {
        "test_stack.py": (
            None,
            "import unittest\n\nfrom stack import Stack\n\n\n"
            "class StackTest(unittest.TestCase):\n"
            "    def test_order(self):\n        s = Stack()\n        s.push(1)\n        s.push(2)\n        self.assertEqual(s.pop(), 2)\n\n"
            "    def test_len(self):\n        s = Stack()\n        s.push(1)\n        self.assertEqual(len(s), 1)\n\n"
            "    def test_empty(self):\n        with self.assertRaises(IndexError):\n            Stack().pop()\n",
        )
    },
    "resolve_todo": {
        "app/billing.py": (
            "    # TODO: clamp percent to the range 0..100 before applying it\n",
            "    percent = max(0, min(100, percent))\n",
        )
    },
}

# 难题集的参考解。整文件替换的写 (None, 新内容)。
HARD_REFERENCE_SOLUTIONS = {
    "cache_invalidation": {
        "store.py": (
            "            return cached\n",
            "            return dict(cached)\n",
        ),
        "store.py#set": ("            self.cache.set(user_id, value)\n", "            self.cache.set(user_id, dict(value))\n            return dict(value)\n"),
        "store.py#update": ("        self.backend[user_id] = record\n", "        self.backend[user_id] = record\n        self.cache.delete(user_id)\n"),
        "store.py#remove": ("        self.backend.pop(user_id, None)\n", "        self.backend.pop(user_id, None)\n        self.cache.delete(user_id)\n"),
    },
    "invoice_rounding": {
        "invoice.py": (
            None,
            "from decimal import ROUND_HALF_UP, Decimal\n\nfrom money import format_amount\n\n\n"
            "def line_total(unit_price, quantity, tax_rate):\n"
            "    amount = Decimal(unit_price) * quantity * (1 + Decimal(tax_rate))\n"
            "    return int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))\n\n\n"
            "def invoice_total(lines):\n    return format_amount(sum(line_total(*line) for line in lines))\n",
        )
    },
    "cli_verbose_flag": {
        "runner.py": (
            None,
            "def run(paths, out, verbose=False):\n    total = 0\n    for path in paths:\n"
            "        with open(path, encoding=\"utf-8\") as handle:\n            count = sum(1 for _ in handle)\n"
            "        if verbose:\n            out.write(f\"{path} {count}\\n\")\n        total += count\n"
            "    out.write(f\"total {total}\\n\")\n    return total\n",
        ),
        "cli.py": ("runner.run(args.paths, out)", "runner.run(args.paths, out, verbose=args.verbose)"),
    },
    "rename_across_package": {
        "shop/__init__.py": ("calc_total", "calculate_total"),
        "shop/pricing.py": ("calc_total", "calculate_total"),
        "shop/checkout.py": ("calc_total", "calculate_total"),
        "shop/report.py": ("calc_total", "calculate_total"),
    },
    "mixed_timezones": {
        "events.py": (
            "from datetime import datetime\n\n\ndef parse_time(text):\n    return datetime.fromisoformat(text)\n",
            "from datetime import datetime, timezone\n\n\ndef parse_time(text):\n"
            "    value = datetime.fromisoformat(text.replace(\"Z\", \"+00:00\"))\n"
            "    if value.tzinfo is None:\n        return value.replace(tzinfo=timezone.utc)\n"
            "    return value.astimezone(timezone.utc)\n",
        )
    },
    "implement_retry": {
        "retry.py": (
            "    raise NotImplementedError\n",
            "    for attempt in range(attempts):\n        try:\n            return fn()\n"
            "        except retry_on:\n            if attempt == attempts - 1:\n                raise\n"
            "            sleep(base_delay * 2**attempt)\n",
        )
    },
    "deep_config_merge": {
        "config.py": (
            "    result = dict(base)\n    result.update(override)\n    return result\n",
            "    result = {}\n    for key in base.keys() | override.keys():\n"
            "        if isinstance(base.get(key), dict) and isinstance(override.get(key), dict):\n"
            "            result[key] = merge(base[key], override[key])\n"
            "        elif key in override:\n            result[key] = override[key]\n"
            "        else:\n            result[key] = dict(base[key]) if isinstance(base[key], dict) else base[key]\n"
            "    return result\n",
        ),
        "config.py#port": ('environ["APP_PORT"]', 'int(environ["APP_PORT"])'),
    },
    "fix_from_ci_log": {
        "utils/paths.py": (
            '    stem, _, ext = name.partition(".")\n    return stem, "." + ext\n',
            '    lead = "." if name.startswith(".") else ""\n'
            '    stem, dot, ext = name[len(lead):].partition(".")\n    return lead + stem, dot + ext\n',
        )
    },
}


def _tasks(path=REAL_TASKS):
    return json.loads(path.read_text(encoding="utf-8"))["tasks"]


ALL_TASKS = [pytest.param(task, REFERENCE_SOLUTIONS, id=task["id"]) for task in _tasks()] + [
    pytest.param(task, HARD_REFERENCE_SOLUTIONS, id=task["id"]) for task in _tasks(HARD_TASKS)
]


@pytest.mark.parametrize(("task", "solutions"), ALL_TASKS)
def test_real_task_is_unsolved_on_fixture_and_solved_by_reference(task, solutions, tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / task["fixture_repo"], repo)
    verifier = normalize_verifier_command(task["verifier"])
    assert subprocess.run(verifier, cwd=repo, shell=True, capture_output=True).returncode != 0

    for key, (old, new) in solutions[task["id"]].items():
        # 同一个文件要改两处时，键写成 "path#说明"。
        path = repo / key.split("#")[0]
        if old is None:
            path.write_text(new, encoding="utf-8")
        else:
            path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    result = subprocess.run(verifier, cwd=repo, shell=True, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_every_real_task_has_a_reference_solution():
    assert {task["id"] for task in _tasks()} == set(REFERENCE_SOLUTIONS)
    assert {task["id"] for task in _tasks(HARD_TASKS)} == set(HARD_REFERENCE_SOLUTIONS)


def test_hard_task_verifier_rejects_edited_tests(tmp_path):
    task = next(task for task in _tasks(HARD_TASKS) if task["id"] == "implement_retry")
    repo = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / task["fixture_repo"], repo)
    (repo / "test_retry.py").write_text("", encoding="utf-8")
    result = subprocess.run(normalize_verifier_command(task["verifier"]), cwd=repo, shell=True, capture_output=True, text=True)
    assert result.returncode != 0
    assert "tests were modified" in result.stderr


def _fake_factory(outputs_by_task):
    def factory(task, workspace):
        return FakeModelClient(list(outputs_by_task[task["id"]]))

    return factory


def test_run_real_eval_counts_pass_format_errors_and_attribution(tmp_path):
    outputs = {
        # 第一次输出是坏 JSON（格式错误），然后改对、给最终答案。
        "fix_off_by_one": [
            "<tool>{not json}</tool>",
            '<tool name="patch_file" path="ranges.py"><old_text>in range(start, end):</old_text><new_text>in range(start, end + 1):</new_text></tool>',
            "<final>fixed</final>",
        ],
        # 直接给出答案但没改代码：verifier 失败。
        "fix_binary_search": ["<final>looks fine to me</final>"],
    }

    result = run_real_eval(
        _fake_factory(outputs),
        benchmark_path=REAL_TASKS,
        label="fake",
        workspace_root=tmp_path,
        task_ids={"fix_off_by_one", "fix_binary_search"},
        artifact_path=tmp_path / "result.json",
    )

    summary = result["summary"]
    assert summary["runs"] == 2
    assert summary["passed"] == 1
    assert summary["pass_at_1"] == 0.5
    assert summary["totals"]["format_errors"] == 1
    assert summary["totals"]["model_calls"] == 4
    assert summary["format_error_rate"] == 0.25
    assert summary["cache_hit_token_ratio"] is None
    assert summary["failure_attributions"] == {"wrong_or_incomplete_edit": 1}
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["summary"] == summary
    assert "| fake | 2 | 50.0% | 25.0% | n/a |" in render_real_eval_markdown([result])


def test_run_real_eval_records_model_errors_as_failures(tmp_path):
    def factory(task, workspace):
        return FakeModelClient([])  # 第一次调用就抛错

    result = run_real_eval(factory, benchmark_path=REAL_TASKS, workspace_root=tmp_path, task_ids={"fix_off_by_one"})

    row = result["rows"][0]
    assert row["passed"] is False
    assert row["failure_attribution"] == "model_error"
    assert row["metrics"]["model_failures"] == 1


def test_trace_metrics_reads_cache_fields_only_when_reported(tmp_path):
    events = [
        {"event": "model_parsed", "kind": "tool", "completion_metadata": {"input_tokens": 100, "output_tokens": 5, "cached_tokens": 80}},
        {"event": "model_parsed", "kind": "final", "completion_metadata": {"input_tokens": 120, "output_tokens": 7}},
        {"event": "run_finished", "stop_reason": "final_answer_returned"},
    ]
    (tmp_path / "trace.jsonl").write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")

    metrics = trace_metrics(load_trace(tmp_path))

    assert metrics["input_tokens"] == 220
    assert metrics["cached_tokens"] == 80
    assert metrics["cache_reported_calls"] == 1
    assert attribute_failure({"passed": True}, metrics) is None


def test_prompt_and_raw_output_are_stored_by_hash(tmp_path):
    result = run_real_eval(
        _fake_factory({"key_error_from_traceback": ["<final>nothing to do</final>"]}),
        benchmark_path=REAL_TASKS,
        workspace_root=tmp_path,
        task_ids={"key_error_from_traceback"},
    )
    run_dir = Path(result["rows"][0]["run_dir"])
    parsed = [event for event in load_trace(run_dir) if event["event"] == "model_parsed"][0]

    prompt = (run_dir / "blobs" / f"{parsed['prompt_sha256']}.txt").read_text(encoding="utf-8")
    raw = (run_dir / "blobs" / f"{parsed['raw_sha256']}.txt").read_text(encoding="utf-8")
    assert "KeyError: 'name'" in prompt
    assert raw == "<final>nothing to do</final>"


def test_extra_tools_enable_delegate_and_child_calls_count_toward_cost(tmp_path):
    # 父 agent 先委派调查，子 agent（同一个假模型）给出结论，父 agent 再改代码。
    outputs = {
        "fix_off_by_one": [
            '<tool>{"name":"delegate","args":{"task":"find why ranges.py drops the last item","max_steps":2}}</tool>',
            "<final>range(start, end) excludes end</final>",
            '<tool name="patch_file" path="ranges.py"><old_text>in range(start, end):</old_text><new_text>in range(start, end + 1):</new_text></tool>',
            "<final>fixed</final>",
        ],
    }

    result = run_real_eval(
        _fake_factory(outputs),
        benchmark_path=REAL_TASKS,
        workspace_root=tmp_path,
        task_ids={"fix_off_by_one"},
        extra_tools=["delegate"],
    )

    row = result["rows"][0]
    assert row["passed"] is True
    assert row["metrics"]["delegate_calls"] == 1
    assert row["metrics"]["child_runs"] == 1
    assert row["metrics"]["child_model_calls"] == 1
    assert row["metrics"]["model_calls"] == 4
    assert result["summary"]["totals"]["child_model_calls"] == 1
    assert result["summary"]["totals"]["delegate_calls"] == 1
    assert result["extra_tools"] == ["delegate"]


def test_delegate_stays_off_without_extra_tools(tmp_path):
    outputs = {
        "fix_off_by_one": [
            '<tool>{"name":"delegate","args":{"task":"look around","max_steps":2}}</tool>',
            "<final>gave up</final>",
        ],
    }

    result = run_real_eval(_fake_factory(outputs), benchmark_path=REAL_TASKS, workspace_root=tmp_path, task_ids={"fix_off_by_one"})

    metrics = result["rows"][0]["metrics"]
    assert metrics["child_runs"] == 0
    assert metrics["child_model_calls"] == 0
