"""评测结果的来历和花费。

个人站的评测页只读 benchmarks/results/。每份结果都要能回答：哪个 Bale 版本、
哪个模型、哪组任务、跑了几次、在什么机器上、花了多少钱。这里集中处理这些字段，
各评测脚本只管自己的 summary 和 rows。

花费按 DeepSeek 官方价目估算，每次调用按调用时刻判断高峰还是非高峰。
不认识的模型记 None（没测到），不算 0。
"""

import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

from ..gitsafe import run_git

RESULT_SCHEMA_VERSION = 3
REPO_ROOT = Path(__file__).resolve().parents[2]

PRICE_SOURCE = "https://api-docs.deepseek.com/quick_start/pricing (checked 2026-11-21)"
# 美元 / 百万 token，非高峰价。高峰价是它的 PEAK_MULTIPLIER 倍。
PRICES = {
    "deepseek-flash": {"model_version": "DeepSeek-V4.1-Flash-1017", "input_cache_hit": 0.003, "input_cache_miss": 0.15, "output": 0.6},
    "deepseek-v4-pro": {"model_version": "DeepSeek-V4-Pro-0813", "input_cache_hit": 0.022, "input_cache_miss": 0.66, "output": 1.98},
}
PEAK_MULTIPLIER = 2


def is_peak(when):
    """DeepSeek 高峰：UTC 周一到周五 01:00–04:00、06:00–10:00（北京时间 9–12 点、14–18 点）。

    价目页说中国法定节假日不算高峰，这里没有节假日表，节假日会被多算成高峰价。
    """
    when = when.astimezone(timezone.utc)
    return when.weekday() < 5 and (1 <= when.hour < 4 or 6 <= when.hour < 10)


def call_cost(model, input_tokens, cached_tokens, output_tokens, when=None):
    price = PRICES.get(model)
    if price is None:
        return None
    cached = int(cached_tokens or 0)
    missed = max(int(input_tokens or 0) - cached, 0)
    cost = (cached * price["input_cache_hit"] + missed * price["input_cache_miss"] + int(output_tokens or 0) * price["output"]) / 1_000_000
    if when is not None and is_peak(when):
        cost *= PEAK_MULTIPLIER
    return cost


class MeteredModelClient:
    """包住任意模型 client，记下每次调用的 token 和估算花费，其余属性原样转发。"""

    def __init__(self, inner, meter):
        self.inner = inner
        self.meter = meter

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def __setattr__(self, name, value):
        if name in ("inner", "meter"):
            object.__setattr__(self, name, value)
        else:
            setattr(self.inner, name, value)

    def complete(self, *args, **kwargs):
        try:
            return self.inner.complete(*args, **kwargs)
        finally:
            self.meter.record(getattr(self.inner, "model", ""), getattr(self.inner, "last_completion_metadata", None))

    def complete_with_tools(self, *args, **kwargs):
        try:
            return self.inner.complete_with_tools(*args, **kwargs)
        finally:
            self.meter.record(getattr(self.inner, "model", ""), getattr(self.inner, "last_completion_metadata", None))


class Meter:
    def __init__(self):
        self.calls = 0
        self.usage_reported_calls = 0
        self.cache_reported_calls = 0
        self.peak_calls = 0
        self.input_tokens = 0
        self.cached_tokens = 0
        self.output_tokens = 0
        self.cost_usd = 0.0
        self.unpriced_calls = 0
        self.response_models = set()

    def wrap(self, client):
        return MeteredModelClient(client, self)

    def record(self, model, usage, when=None):
        when = when or datetime.now(timezone.utc)
        usage = usage or {}
        self.calls += 1
        if usage.get("response_model"):
            self.response_models.add(str(usage["response_model"]))
        if usage.get("input_tokens") is None:
            return
        self.usage_reported_calls += 1
        self.input_tokens += int(usage.get("input_tokens") or 0)
        self.output_tokens += int(usage.get("output_tokens") or 0)
        if "cached_tokens" in usage:
            self.cache_reported_calls += 1
            self.cached_tokens += int(usage.get("cached_tokens") or 0)
        self.peak_calls += int(is_peak(when))
        cost = call_cost(model, usage.get("input_tokens"), usage.get("cached_tokens"), usage.get("output_tokens"), when)
        if cost is None:
            self.unpriced_calls += 1
        else:
            self.cost_usd += cost

    def to_dict(self):
        return {
            "model_calls": self.calls,
            # 请求失败等情况下 provider 没返回 usage，这些调用不计入 token 和花费。
            "calls_without_usage": self.calls - self.usage_reported_calls,
            "peak_calls": self.peak_calls,
            "input_tokens": self.input_tokens,
            "cached_tokens": self.cached_tokens if self.cache_reported_calls else None,
            "output_tokens": self.output_tokens,
            # 模型不在价目表里时没法估算，记 None。
            "cost_usd": None if self.unpriced_calls or not self.usage_reported_calls else round(self.cost_usd, 6),
            "price_source": PRICE_SOURCE,
            "response_models": sorted(self.response_models),
        }


def file_sha256(*paths):
    """任务集的哈希：任务文件本身加上它引用的夹具目录里的每个文件。"""
    sha = hashlib.sha256()
    for path in paths:
        path = Path(path)
        files = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file() and "__pycache__" not in item.parts)
        for item in files:
            sha.update(str(item.relative_to(REPO_ROOT) if item.is_relative_to(REPO_ROOT) else item.name).encode("utf-8"))
            sha.update(b"\0")
            sha.update(item.read_bytes())
    return sha.hexdigest()


def task_set_sha256(benchmark_path):
    benchmark_path = Path(benchmark_path).resolve()
    tasks = json.loads(benchmark_path.read_text(encoding="utf-8")).get("tasks", [])
    fixtures = sorted({REPO_ROOT / task["fixture_repo"] for task in tasks if task.get("fixture_repo")})
    return file_sha256(benchmark_path, *fixtures)


def _git(*args):
    try:
        return run_git(args, REPO_ROOT).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def bale_version():
    try:
        return metadata.version("bale")
    except metadata.PackageNotFoundError:
        # 在别的环境里（例如对照组 mini-swe-agent 的环境）跑时 bale 没装，读 pyproject。
        match = re.search(r'^version = "([^"]+)"', (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.MULTILINE)
        return match.group(1) if match else ""


def code_state():
    return {
        "bale_version": bale_version(),
        "commit": _git("rev-parse", "HEAD"),
        # 有未提交改动时结果对不上任何 commit，评测页要标出来。
        "dirty": bool(_git("status", "--porcelain", "--", "bale", "scripts", "benchmarks/real_tasks.json", "benchmarks/hard_tasks.json", "benchmarks/fixtures")),
    }


def machine():
    # 不记主机名和用户名，只记会影响结果的环境。
    return {"os": platform.system(), "os_release": platform.release(), "arch": platform.machine(), "python": platform.python_version(), "cpu_count": os.cpu_count()}


def model_runtime(client, provider):
    """client 是 _build_model_client 返回的对象（或它的 Metered 包装）。"""
    inner = getattr(client, "inner", client)
    model = str(getattr(inner, "model", "") or "")
    thinking = getattr(inner, "thinking", None)
    return {
        "provider": provider,
        "model": model,
        "model_version": PRICES.get(model, {}).get("model_version", ""),
        "thinking": None if thinking is None else thinking.get("type") != "disabled",
    }


def benchmark_info(benchmark_id, group, title, task_source, benchmark_path=None, task_count=None):
    """task_source：fixture（自造夹具）、real（真实仓库的任务）或 synthetic（合成会话，不调模型）。"""
    info = {"id": benchmark_id, "group": group, "title": title, "task_source": task_source}
    if benchmark_path is not None:
        path = Path(benchmark_path).resolve()
        info["task_set"] = str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else path.name
        info["task_set_sha256"] = task_set_sha256(path)
        info["task_count"] = len(json.loads(path.read_text(encoding="utf-8")).get("tasks", []))
    if task_count is not None:
        info["task_count"] = task_count
    return info


def result_path(benchmark_id, variant, runtime):
    """benchmarks/results/<benchmark>/<版本>-<commit 前 7 位>-<变体>.json"""
    version = runtime.get("bale_version") or "dev"
    commit = (runtime.get("commit") or "nocommit")[:7]
    return REPO_ROOT / "benchmarks" / "results" / benchmark_id / f"{version}-{commit}-{variant}.json"


def build_result(benchmark, runtime, summary, rows, command, repeat, meter=None, headline=None, extra=None):
    """统一的结果信封。benchmark 至少带 id、group、title、task_source。"""
    result = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "benchmark": benchmark,
        "runtime": {"agent": "bale", **code_state(), **runtime},
        "reproducibility": {
            "command": command,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "repeat": repeat,
            "machine": machine(),
        },
        "cost": meter.to_dict() if meter is not None else None,
        "headline": headline,
        "summary": summary,
        "rows": rows,
    }
    if meter is not None and meter.response_models:
        result["runtime"]["response_models"] = sorted(meter.response_models)
    if extra:
        result.update(extra)
    return result


def write_result(result, path, secrets=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    # 结果要公开：本机的家目录和临时目录换成占位符，不暴露用户名。
    for prefix, placeholder in ((tempfile.gettempdir(), "$TMP"), (os.path.realpath(tempfile.gettempdir()), "$TMP"), (str(Path.home()), "~")):
        text = text.replace(prefix, placeholder)
    # 模型的回答里也可能贴出被截断的路径，按形状再清一遍。
    text = re.sub(r"(?:/private)?/var/folders/[^\s\"'\\]*", "$TMP", text)
    text = re.sub(r"/(?:Users|home)/[^/\s\"'\\]+", "~", text)
    _refuse_secrets(text, secrets)
    path.write_text(text, encoding="utf-8")
    return path


def _refuse_secrets(text, secrets=()):
    # 结果文件要提交进仓库，写之前确认没把 key 带进去。
    named = [(name, value) for name, value in os.environ.items() if any(word in name.upper() for word in ("KEY", "TOKEN", "SECRET"))]
    for name, value in [*named, *(("secret", value) for value in secrets)]:
        if value and len(value) >= 16 and value in text:
            raise ValueError(f"result contains the value of {name}; refusing to write it")
