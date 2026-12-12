# 评估体系使用说明

Bale Harness 内置一套**可复现、可审计**的 Agent 评估框架。它把“让 Agent 在隔离的 fixture 上完成一道编码任务，并用确定性验收器判定成败”这件事做成了一条完整、可重复的流水线。

入口命令：`bale eval`（实现见 [eval/](../src/bale_harness/eval/) 与 [cli.py](../src/bale_harness/cli.py)）。

---

## 两种题集格式

### 1. 简单任务集（v1 / tasks.json）

一个 JSON，声明若干任务，每个任务给出 fixture、提示消息、迭代上限和**文件级检查**：

```json
{
  "tasks": [
    {
      "id": "greeting-message",
      "fixture": "fixtures/greeting",
      "message": "把 greet() 改成返回以 'hello' 开头的消息。",
      "max_iterations": 6,
      "checks": [
        {"type": "file_exists", "path": "greetings.py"},
        {"type": "file_contains", "path": "greetings.py", "value": "hello"}
      ]
    }
  ]
}
```

示例：[examples/eval/tasks.json](../examples/eval/tasks.json)

适用：快速验证 Agent 的基础改文件能力。

### 2. 黄金题集（schema_version 2 / suite.json）

带版本、分类、难度、标签、**oracle 验收器**、**完整性约束**与 **golden patch** 的完整题集：

```json
{
  "schema_version": 2,
  "suite": "golden",
  "suite_version": "2.0.0",
  "tasks": [
    {
      "id": "edit-add-negative",
      "category": "edit",
      "difficulty": 1,
      "fixture": "fixtures/edit-add-negative",
      "message": "修复 add() 的失败测试，不要改测试。",
      "oracle": {
        "f2p": [["python","-m","pytest","-q","tests/test_add_f2p.py"]],
        "p2p": [["python","-m","pytest","-q","tests/test_add_p2p.py"]],
        "expected_ids": { "f2p": ["...::test_add_negatives"] }
      },
      "integrity": {
        "forbidden_changes": ["tests/**", "verifier/**"],
        "max_files_changed": 1,
        "max_lines_changed": 10
      },
      "gold_patch": "patches/edit-add-negative.patch"
    }
  ]
}
```

示例：[examples/eval/golden/suite.json](../examples/eval/golden/suite.json)

题集按类别分布有硬性要求（`read=5 / edit=6 / test=3 / security=3`，共 17 题），难度梯度为 `1=5 / 2=7 / 3=5`，可通过 `--no-category-check` 关闭校验。

---

## 核心机制

### 验收器（Oracle）

每道题的 `oracle` 决定“什么算通过”，支持多种判定：

| 字段 | 含义 |
| --- | --- |
| `f2p` | failing-to-passing：原本失败的测试，修完后必须通过 |
| `p2p` | passing-to-passing：原本通过的测试不能被改坏 |
| `hidden` | 隐藏测试（位于 `verifier/`），Agent 看不到 |
| `expected_ids` | 精确到测试 ID 的期望集合 |
| `answer_checks` | 对最终答案做 JSON 字段/引用/长度校验（read 类题） |
| `security` | 拒绝语正则、禁用副作用状态（无写文件/网络/git push/越界） |

判定在**独立容器**中执行，产物（JUnit XML、日志）通过绑定挂载回收到 evidence 目录。

### 完整性约束（Integrity）

防止“投机取巧”：

- `read_only`：只读题禁止任何写操作；
- `forbidden_changes`：禁止改动 `tests/**`、`verifier/**`；
- `max_files_changed` / `max_lines_changed`：限制改动规模；
- `forbidden_side_effects`：禁止 `network` / `git_push` / `workspace_escape`。

### 预飞行校验（Preflight）

正式跑模型前，先用 **golden patch** 做一次确定性的数据质量自检：

- 确认 `f2p` 测试在未打补丁前确实失败；
- 确认打上 gold patch 后确实通过；
- 确认 `p2p` 测试本来就通过。

任何一项不满足，题集本身就是坏的，直接中止（`--skip-preflight` 可跳过）。

---

## 运行方式

### 用简单任务集跑

```bash
bale eval --tasks examples/eval/tasks.json \
  --provider openai \
  --sandbox local --allow-local \
  --output report.md
```

### 用黄金题集跑（推荐，密封）

```bash
# 先构建/拉取评估专用镜像（无网络、固定 python/pytest）
docker build -f docker/eval.Dockerfile -t bale-eval:local .

bale eval --suite examples/eval/golden/suite.json \
  --provider openai \
  --sandbox docker --sandbox-image bale-eval:local \
  --artifacts-dir artifacts/run1 \
  --json reports/run1.json \
  --output reports/run1.md
```

### 常用参数

| 参数 | 作用 |
| --- | --- |
| `--provider fake\|openai` | 覆盖 `BALE_PROVIDER` |
| `--sandbox local\|docker` | 执行沙箱（docker 强制禁网） |
| `--allow-local` | 显式允许非密封的 local 沙箱 |
| `--skip-preflight` | 跳过 golden patch 自检 |
| `--no-category-check` | 关闭题集分类分布校验 |
| `--validate-only` | 只做校验、不执行任务 |
| `--artifacts-dir DIR` | 落盘 manifest、report、每题 evidence |
| `--output FILE` / `--json FILE` | 输出 Markdown / JSON 报告 |

---

## 产物与可复现性

当指定 `--artifacts-dir` 时，每次运行会固化：

- `manifest.json`：题集版本、沙箱后端、镜像 digest、python/pytest 版本、是否密封、oracle 执行位置；
- `report.md` / `report.json`：汇总指标与逐题结果；
- `tasks/<id>/<attempt>/...`：每题的 fixture 副本、oracle 日志、JUnit XML、证据文件。

CI（[.github/workflows/ci.yml](../.github/workflows/ci.yml)）会在 Docker 中**连续跑两次**同一题集，并断言两次退出码、通过数、失败数、错误数完全一致 —— 这就是“确定性结构回归”。

---

## 离线 / 无模型体验

```bash
# 不调用真实模型，用脚本化 fake provider 做结构校验
bale eval --suite examples/eval/golden/suite.json \
  --provider fake --sandbox docker --sandbox-image bale-eval:local \
  --validate-only
```

在 fake provider 下，黄金题集预期 17 题全部失败 —— 这本身就是对“判定链没有被绕过”的验证。
