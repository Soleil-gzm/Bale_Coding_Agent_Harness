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
| P4 | baseline digest 是本机 image ID，别人拉不到 | CI 推送 GHCR，产出可拉取的 `name@sha256:...` 到 `eval-image.ref` |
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
| CI commit | 构建并推送 GHCR 镜像，结构回归用 digest 运行 |

**关键设计点**

- 验收容器**不能复用 agent 容器**：`verification` 是从 agent workspace 复制、恢复受保护测试、注入 hidden 之后的第三份目录，复用会让模型提前看到 hidden。
- 每条 oracle pytest 命令起一个 fresh 容器（`--rm`、禁网、只读根文件系统、非 root、资源限额），与 agent 工具命令同样的硬化参数。
- JUnit 路径在宿主是绝对路径，容器内无效；`SandboxCommandRunner.map_junit_path()` 把 `<evidence>/f2p_0.xml` 映射为 `/bale-evidence/f2p_0.xml`，XML 通过可写 bind mount 回传。
- `preflight_task()` 保持宿主 runner：它是题目自检（gold patch 校验），不跑模型、秒级，也不涉及 hidden 泄露，没必要起容器。

---

## 3. 复现命令

```bash
# 1) 构建并推送（CI 自动完成；本地需有 GHCR 权限）
docker build -f docker/eval.Dockerfile \
  --build-arg BASE_IMAGE=python@sha256:<digest> \
  -t ghcr.io/<owner>/<repo>-eval:sha-<commit> .
docker push ghcr.io/<owner>/<repo>-eval:sha-<commit>
REF=$(docker image inspect ghcr.io/<owner>/<repo>-eval:sha-<commit> \
  --format '{{index .RepoDigests 0}}')
printf '%s\n' "$REF" > eval-image.ref

# 2) 用 digest 跑评测
docker pull "$(cat eval-image.ref)"
bale eval --suite examples/eval/golden/suite.json \
  --sandbox docker --sandbox-image "$(cat eval-image.ref)" \
  --artifacts-dir artifacts/hermetic-run \
  --json reports/hermetic-run.json
```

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

## 4. 遗留边界

1. **本机未做真实容器端到端验证**：Docker Desktop daemon 在这台机器上不可用，容器路径由 fake sandbox 单测（`tests/test_eval_oracle.py`）与 CI（ubuntu runner 真跑）验证。本机全量测试 593 passed / 7 skipped 是容器改动之前的基线，改动后相关子集 74 passed / 1 skipped。
2. **基础镜像默认仍是 tag**：`docker/eval.Dockerfile` 的 `BASE_IMAGE=python:3.11-slim` 可被 `--build-arg` 覆盖为 digest；本机网络拿不到 Docker Hub 的权威 digest，因此没有编造一个哈希写死。CI 可在 buildx 步骤解析后注入。
3. **旧 baseline 作废**：`golden-v1.json` 的 `hermetic=true` + `oracle_execution=host` 与新口径不可比，需要重跑并重新冻结。
4. **每题多起一次容器**，评测耗时增加；evidence 回传依赖 bind mount 权限，CI Linux 上非 root 用户需要对挂载目录可写。
5. **Fork PR 无 GHCR 写权限**：CI 回退到本地构建镜像，`hermetic` 为 false（没有可拉取 ref），结构回归仍跑但断言改为 container execution + 非 hermetic。
