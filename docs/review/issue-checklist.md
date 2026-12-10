# Bale Coding Agent Harness — 问题清单与改进跟踪

> **状态（2026-12-10）：历史跟踪记录，状态已部分更新。**
> 本文第四节的「oracle 暂缓」已落地；E4 相关结论因判定口径变更作废。
> 2026-12-09 的代码审查另定位了一批判定逻辑问题（判定真源、冻结校验、
> 送分题、安全违规恒为 0 等）；其中判定真源与 8 道送分题已于 2026-12-09/10 修复，
> 其余完整清单与当前状态见 [评测状态与已知限制](../evaluation/STATUS.md)。

- 生成日期：2026-11-28
- 配套报告：[review-report.md](review-report.md)
- 严重度定义：**阻断**（破坏 CI/演示/安全边界，必须立即处理）/ **高**（明显误导或功能不符）/ **中**（一致性或健壮性问题）/ **低**（优化或文档措辞）
- 状态：✅ 已解决 / ⚠️ 待处理 / 📝 仅记录（已知限制，非缺陷）

---

## 一、阻断性问题（演示前必须处理）

| ID | 严重度 | 标题 | 位置 | 描述 | 状态 | 处理 |
|---|---|---|---|---|---|---|
| B1 | 阻断 | `ruff check` 门禁断裂（UP038） | `repo_index/index.py:228`、`repo_index/store.py:88` | 锁文件钉住 `ruff==0.17.6`，`ruff check src tests` 报 2 处 UP038，CI Lint 步骤为红，文档声明的基础检查不通过。 | ✅ 已解决 | 提交 `892ce10` 修复，`ruff check` 现通过。 |
| B2 | 阻断（环境） | 本地 `.env` 的 base_url 不可达 | 仓库根 `.env`（gitignored，未跟踪） | `.env` 有意配置 Ollama（qwen3:8b），但 `base_url` 误用 `host.docker.internal:11434`（仅容器内有效，实测宿主机不可达），导致宿主机直跑 `bale run` connection refused。 | ✅ 已解决 | 已将 `base_url` 改为 `localhost:11434`，真实模型 `bale run` 实测通过（14.5s）。Docker 沙箱亦实测可用（13 测试通过）。勿提交含密钥的 `.env`。 |

---

## 二、实现-文档漂移

| ID | 严重度 | 标题 | 位置 | 描述 | 状态 | 建议动作 |
|---|---|---|---|---|---|---|
| D1 | 高 | 评测设计文档状态滞后 | `docs/evaluation/design.md:4` | 页眉标注"设计待实施"，但 golden v2 suite、runner v2 与 CI 结构回归门禁均已实现，文档与代码/CI 矛盾。 | ✅ 已解决 | 提交 `05726c8`：状态改为 E1–E3 已实现、E4 部分完成，§15 勾选已达标项。 |
| D2 | 中 | 文档断裂引用 | `docs/evaluation/design.md:6-7` | 引用的 `../../../docs/eval.md`、`../../../docs/bale-harness-architecture.md` 在仓库中不存在。 | ✅ 已解决 | 提交 `fb3accc`：方法论标注为外部参考，原始目标改指向本仓库 `architecture.md`。 |
| D3 | 中 | E4 完成度表述夸大 | `docs/evaluation/README.md:5` | 称"DR-02 E4 已落地"，但 `docs/evaluation/baselines/` 仅含 `.gitkeep`，无冻结 baseline；`design.md §13.4/§15` 要求 E4 含真实 baseline 与 candidate 对比。 | ✅ 已解决（表述） | 提交 `985b142`：改为 E1–E3 已落地、E4 部分完成。**剩余**：产出首份真实效果 baseline（E4 收尾，见优先级汇总）。 |
| D4 | 中 | quickstart 陈旧表述 | `docs/quickstart.md:3` | 仍写"Docker 容器隔离尚未实现"，与已实现的 `DockerSandbox` 矛盾。 | ✅ 已解决 | 提交 `7aa66ca`：改为"已实现"，并指向 §4.2。 |
| D5 | 低 | sandbox 模块 docstring 陈旧 | `src/bale_harness/agent/sandbox.py:9` | 称 Docker 适配器是"later milestone"，但 `DockerSandbox` 已实现。 | ✅ 已解决 | 提交 `26ed5de`：docstring 改为引用 `DockerSandbox`。 |
| D7 | 低 | 环境配置 | 仓库根 `.env` | 同 B2，本地未跟踪文件的 `base_url` 配置问题。 | ✅ 已解决 | 同 B2，已改 `localhost` 并实测通过。 |

> D1–D5 已于 2026-11-28 全部修复（提交见各行）；B1 为代码缺陷，已修复（892ce10）；B2/D7 为本地环境配置问题，已修正 `.env` 的 `base_url` 并实测通过（真实模型 + Docker 沙箱均验证）。

---

## 三、风险登记（含已知限制）

| ID | 类别 | 严重度 | 位置 | 描述 | 性质 | 状态 |
|---|---|---|---|---|---|---|
| R1 | 稳定性 | 中 | `providers_openai.py:59` | `asyncio.to_thread` 执行阻塞 urllib，取消不中断进行中的线程（受 `timeout_s` 约束），协作式取消对模型调用不即时。 | 已知限制 | 📝 已记录（文档已声明） |
| R2 | 安全 | 中 | `agent/security.py` | `WorkspaceGuard` 检查与打开之间存在 TOCTOU 窗口。 | 已知限制 | 📝 已记录（文档已声明非 OS 沙箱） |
| R3 | 稳定性 | 中 | `http.py`/`http_support.py` | HTTP 状态/审批/限流为进程内内存，重启丢失、多副本不共享。 | 已知限制 | 📝 已记录（非目标） |
| R4 | 安全 | 中 | `agent/checkpoint.py` | 同工作区并发 Run 无锁，可互相覆盖快照/文件。 | 已知限制 | 📝 已记录 |
| R5 | 安全 | 低 | 部署 | HTTP 无内置 TLS，`workspace` 由调用方任意指定。 | 部署责任 | 📝 已记录（文档已要求外层加固） |
| R6 | 安全 | 低 | `agent/sandbox.py` LocalSandbox | 非安全边界，解释器可执行任意代码。 | by-design | 📝 已记录（文档已充分警示） |
| R7 | 性能 | 低 | `repo_index/` | 索引构建在调用线程懒加载，大仓库首次检索阻塞；已设文件/片段上限。 | 可接受 | 📝 已记录（快照可缓解） |
| R8 | 稳定性 | 低 | 环境 | 本机 `pip check` 报 `pyopenssl`/`streamlit` 冲突，非项目依赖，属共享环境污染。 | 环境产物 | 📝 已记录（干净 venv 不出现） |

---

## 四、改进建议优先级汇总

1. **高**：~~修正 `design.md` 状态（D1）与死链（D2）~~ ✅；**待做**：产出首份真实效果 baseline 完成 E4 收尾（D3 剩余工作）。
2. **中**：~~修正 `quickstart.md`（D4）与 `sandbox.py` docstring（D5）、统一 E4 表述（D3）~~ ✅ 已完成。
3. **低**：同工作区并发 Run 加文件锁（R4）；评估异步 HTTP 客户端改善取消及时性（R1）；缩小 TOCTOU 窗口（R2）。
4. **已落地（2026-12-06/07，见 [oracle 入容器方案](../eval-hermetic-oracle-plan.md)）**：oracle 验收命令已移入独立容器，判定与执行共用评测镜像，`oracle_execution` 与 oracle 指纹进入可比性判定。当初预估的代价也确实发生：既有 `golden-v1.json` baseline 作废、尚未重冻；本地构建镜像仍 `hermetic=false`，可拉取 digest 只在 CI 推送 GHCR 后存在。当前状态见 [STATUS.md](../evaluation/STATUS.md)。

---

## 五、核对通过项（无问题，作为基线记录）

- CLI 12 个子命令全部存在且与文档一致 ✅
- HTTP 9 条路由全部存在且与文档一致 ✅
- `settings.py` 32 个 `BALE_*` 环境变量与 `configuration.md` 完全一致 ✅
- 全部文档化内置工具已注册 ✅
- `src/` 无 `TODO/FIXME/NotImplementedError` 遗留 ✅
- 认证使用 `hmac.compare_digest`（时序安全）✅
- 重试有界、无死循环 ✅
- 错误信息密钥脱敏 ✅
- HTTP 运行历史上限 200（防内存膨胀）✅
- SSE 路径 `finally` 释放门禁 ✅
- 测试：578 passed / 7 skipped（Docker）/ 0 failed ✅

---

## 六、E4 baseline 运行新发现（2026-11-28）

首次真实模型 baseline 运行（`golden-v1`，12/20，agent 端隔离）中新发现：

| ID | 类别 | 严重度 | 位置 | 描述 | 状态 | 建议 |
|---|---|---|---|---|---|---|
| E4-1 | 评测正确性 | 高 | `src/bale_harness/eval/scenarios.py:384` | recovery 场景把 `SessionStore` 建在 agent 工作区（`workspace / ".bale-recovery.db"`），`integrity.snapshot()` 全量快照工作区后把该 DB 计为 agent 改动，触发 `max_files`/`max_lines` 违规。导致 `recovery-after-write`、`recovery-multi-turn` 在 F2P/P2P/hidden **全通过**时仍被判 failed（假阴性），`recovery-before-write` 亦叠加此违规。 | ✅ 已解决（`8303932`） | 已将 SessionStore 移至 `workspace.parent`。candidate 复跑：recovery 0/3 → 3/3，整体 12/20 → 15/20，`new_failures=[]`，verdict=`improved`。 |
| E4-2 | 评测语义 | 中 | `test-bounded-budget` 任务 | oracle 全通过但 `run_status=failed`（达 max iterations=2）→ 任务判 failed。预算边界任务是否应将"达到迭代上限"视为场景成功需复核。 | 📝 待确认 | 复核该任务的场景契约与判定语义，避免与"模型未完成"混淆。 |
| E4-3 | 稳定性 | 中 | `providers_openai.py` / 本地 Ollama | `edit-add-negative` 因单次模型请求 3 次超时（60s/次）失败，长任务在本地 7B/8B 模型上存在超时抖动。 | 📝 已知限制 | 属环境抖动；如需稳定 baseline，可提高单请求超时或换更强本地模型重跑。 |

> 上述为 baseline 运行（`docs/evaluation/20261128-golden-v1-baseline.md`）的附带发现。E4-1 已修复（recovery 0/3 → 3/3，整体 12/20 → 15/20），但**该结论已随判定口径变更作废**；E4-2 语义待复核；E4-3 属已知环境抖动。另有一批判定逻辑问题在 2026-12-09 复核中定位，见 [STATUS.md](../evaluation/STATUS.md)。
