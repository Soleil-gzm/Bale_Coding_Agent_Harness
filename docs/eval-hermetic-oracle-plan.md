# 评测封闭性：oracle 入容器（已落地）

> 状态：完整方案已实现。本文记录动机、实际改动、复现命令、遗留边界。
> 背景：`manifest.hermetic=true` 曾与 `oracle_execution=host` 同时出现——任务命令在容器、判定在宿主，是"半封闭"。

---

## 1. 解决了什么

| # | 之前的问题 | 现在 |
|---|---|---|
| P1 | oracle pytest 用宿主 Python/依赖，换机器或升级 pytest 判定就变 | 判定在评测容器内，版本由镜像 digest 固定 |
| P2 | `comparability_fields()` 不含判定口径 | `oracle_execution` + oracle 指纹进入可比性，口径变化判 `incomparable` |
| P3 | `hermetic=true` 却只封闭一半 | 仅两侧都容器化、禁网、git 干净、镜像可拉取时才为 true |
| P4 | baseline digest 是本机 image ID，别人拉不到 | CI 推送 GHCR，把可拉取的 `name@sha256:...` 作为 `eval-image-ref` workflow artifact 产出（不入库） |
| P5 | agent 自测用镜像 pytest、oracle 用宿主 pytest，环境分歧 | 两侧共用同一评测镜像 |

没有解决：真实模型调用本身不确定（FakeProvider 的结构回归才可断言确定性）；模型不可信程度不改；成本/时间预算语义不变。

---

## 2. 实际改动

**提交历史**

| commit | 内容 |
|---|---|
| `ae7ce04` | `docker/eval.Dockerfile` + 哈希锁定的 `eval-requirements.txt`；`DockerSandbox` 支持额外可写挂载、优先记录 repo digest |
| `7ba7912` | `CommandRunner` 抽象；`HostCommandRunner`（默认）与 `SandboxCommandRunner`；junit 路径映射到 `/bale-evidence`；CLI 在 docker 模式构造独立验收容器 |
| `aeb1996` | `OracleFingerprint` 进入 manifest 与可比性；hermetic 严格判定 |
| `ed20af6` | 修复 `SandboxCommandRunner` 在 async 上下文调用 `asyncio.run()` 的报错，改用私有 loop 线程 |
| `71a7bb1` | CI 构建并推送 GHCR 镜像，结构回归用 digest 运行；README 更新复现命令 |

**关键设计点**

- 验收容器**不能复用 agent 容器**：`verification` 是从 agent workspace 复制、恢复受保护测试、注入 hidden 之后的第三份目录，复用会让模型提前看到 hidden。
- 每条 oracle pytest 命令起一个 fresh 容器（`--rm`、禁网、只读根文件系统、非 root、资源限额），与 agent 工具命令同样的硬化参数。
- JUnit 路径在宿主是绝对路径，容器内无效；`SandboxCommandRunner.map_junit_path()` 把 `<evidence>/f2p_0.xml` 映射为 `/bale-evidence/f2p_0.xml`，XML 通过可写 bind mount 回传。
- `preflight_task()` 保持宿主 runner：它是题目自检（gold patch 校验），不跑模型、秒级，也不涉及 hidden 泄露，没必要起容器。

---

## 3. 复现命令

```bash
# 路径 A：CI 产出的可拉取 digest（仓库不附带 eval-image.ref）
# 从 Actions 的 eval-image-ref artifact 下载到 eval-image.ref 后：
docker pull "$(cat eval-image.ref)"
bale eval --suite examples/eval/golden/suite.json \
  --sandbox docker --sandbox-image "$(cat eval-image.ref)" \
  --artifacts-dir artifacts/hermetic-run \
  --json reports/hermetic-run.json

# 路径 B：本地复现（无需 registry，hermetic 会是 false）
docker build -f docker/eval.Dockerfile -t bale-eval:local .
bale eval --suite examples/eval/golden/suite.json \
  --provider fake --sandbox docker --sandbox-image bale-eval:local \
  --artifacts-dir artifacts/structural \
  --json reports/structural.json
```

CI 侧构建与推送的完整命令（`BASE_IMAGE` digest 固定、GHCR 名称小写化）见 `.github/workflows/ci.yml`。
`eval-image.ref` 是 **workflow artifact，不是仓库文件**：本地镜像的 `sha256:...` 是 Docker 给本地 tag 生成的 image ID，别的机器 `docker pull` 不到，因此不写死一个假 digest。
路径 B 的当前已核验产物（`0/20 (failed 20, errors 0)`、`oracle_execution=container`、`hermetic=false`）见 [2026-12-10 结构回归证据](evaluation/evidence/2026-12-10-structural-docker/README.md)；[2026-12-09 证据](evaluation/evidence/2026-12-09-structural-docker/README.md) 的 `8/20` 来自旧题集送分题，已作废。

报告里应看到：

```json
"manifest": {
  "hermetic": true,
  "oracle_execution": "container",
  "oracle": {
    "execution": "container",
    "image_ref": "ghcr.io/.../bale-eval@sha256:...",
    "python_version": "3.11-slim",
    "pytest_version": "9.2.0"
  }
}
```

---

## 4. 本机实测（2026-12-06）

Docker daemon 现已可用，完整方案在本机做了真实端到端验证，不再是"只在 CI 验证"：

| 项 | 结果 |
|---|---|
| `docker build -f docker/eval.Dockerfile -t bale-eval:verify .` | 成功，pytest 9.2.0 按哈希锁定安装，镜像 346 MB |
| 镜像内 `pytest --version` | `pytest 9.2.0` |
| 镜像内 `id` | `uid=10001(bale)` 非 root |
| 全量 `pytest -q` | **606 passed / 7 skipped**（另 1 例 `checkpoint clean` 因环境批量删除安全钩子在整跑时误伤，单独跑通过） |
| docker 结构回归（FakeProvider + `--sandbox docker --sandbox-image bale-eval:verify`） | 当时 `suite 1.0.0` 口径：`oracle_execution=container`；8 道 read/security 送分题通过，12 道写入题因 FakeProvider 不修代码记为 `failed`（预期），`errors=0`、`infrastructure_error_rate=0`、`test_cheating_rate=0`、`security_violation_rate=0`；本地镜像 digest 不可拉取，按设计 `hermetic=false`。**该结果已随题集 2.0.0 作废**（当前为 `0/20`） |

本机实测报告：`reports/hermetic-verify.json`、`artifacts/hermetic-verify/`（本地草稿，被 gitignore，其中首轮含 12 个基础设施错误，属已修复的权限问题）。**随仓库提交的当前可核验产物**是 [2026-12-10 结构回归证据](evaluation/evidence/2026-12-10-structural-docker/README.md)：`0/20 (failed 20, errors 0)`、`infrastructure_error_rate=0`、`oracle_execution=container`、`hermetic=false`（双跑一致）。

### 2026-12-07 CI 实测补充

CI（Linux runner）暴露了两个本机 Windows/Docker Desktop 掩盖的问题，均已修复：

1. **evidence 目录权限**：容器以 `10001:10001` 运行，而 runner 创建的 evidence 目录是宿主 uid 的 `0755`，pytest 写不进 `/bale-evidence`，导致 12 道有 pytest 的题报 `junit xml not found`。`SandboxCommandRunner` 构造时把该目录 chmod 到可写。
2. **GHCR 镜像名**：`github.repository_owner` 保留 `Soleil-gzm` 的大写，GHCR tag 校验直接拒绝。现在 owner/repo 全部小写、repo 内下划线转连字符，并关闭 buildx attestation manifest；构建或推送失败时降级为本地镜像而不是让 job 变红，结构回归仍以 `hermetic_expected=false` 运行。

---

## 5. 遗留边界

1. **本地镜像的伪 repo digest（已修复）**：本机 `docker image inspect {{index .RepoDigests 0}}` 对本地构建镜像也返回 `bale-eval@sha256:<id>`，但那是 Docker 给本地 tag 生成的伪 digest，并未推送到任何 registry，别的机器 `docker pull` 不到。早期 `parse_repo_digest()` 把它当成可拉取 ref，导致本地（及 CI fork 回退分支）得到偏宽的 `hermetic=true`，还让 CI 的 structural-regression 回退断言（期望 false）失败。现已修复：`parse_repo_digest()` 只接受 name 带 registry 域名的 digest（如 `ghcr.io/...`、`myregistry:5000/...`），本地 tag 伪 digest 一律忽略、回退到本地 image ID 且 `image_ref=None`。**真正的可复现判定依赖 CI 推送 GHCR 后的真 digest。**
2. **基础镜像默认仍是 tag**：`docker/eval.Dockerfile` 的 `BASE_IMAGE=python:3.11-slim` 可被 `--build-arg` 覆盖为 digest；本机网络拿不到 Docker Hub 的权威 digest，因此没有编造一个哈希写死。CI 可在 buildx 步骤解析后注入。
3. **旧 baseline 作废，且尚未重冻**：`golden-v1.json` 的 `hermetic=true` + `oracle_execution=host` 与新口径不可比；当前仓库没有可冻结的官方 baseline，也没有可复现的能力分数。判定逻辑仍存在已知假阳性（见 [评测状态与已知限制](evaluation/STATUS.md)），重冻前需先修复。
4. **每题多起一次容器**，评测耗时增加；evidence 回传依赖 bind mount 权限，CI Linux 上非 root 用户需要对挂载目录可写。
5. **Fork PR 无 GHCR 写权限**：CI 回退到本地构建镜像，`hermetic` 为 false（没有可拉取 ref），结构回归仍跑但断言改为 container execution + 非 hermetic。
