# 评测镜像：唯一允许判定题目结果的环境。
#
# 它刻意与部署用的 Dockerfile 分开：部署镜像跑 harness 服务，
# 本镜像只装固定版本的 Python/pytest 工具链，
# 同时供 agent 的 run_tests 工具和 oracle 验收器使用。
# 两侧共用同一镜像，可消除「模型自测通过、oracle 却失败」
# 这类环境漂移。
#
# 基础镜像 tag 可覆盖，便于 CI 注入 registry digest：
#   docker build -f docker/eval.Dockerfile \
#     --build-arg BASE_IMAGE=python@sha256:<digest> -t bale-eval:ci .
# 按 digest 固定基础镜像可做到字节级可复现；把生成的
# repo digest 记入 eval-image.ref，运行时以 name@sha256:... 引用。

ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG DEBIAN_MIRROR=deb.debian.org

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONIOENCODING=utf-8

WORKDIR /workspace

RUN if [ "${DEBIAN_MIRROR}" != "deb.debian.org" ]; then \
        sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 bale \
    && useradd --uid 10001 --gid bale --create-home --shell /usr/sbin/nologin bale \
    && mkdir -p /workspace /bale-evidence \
    && chown -R bale:bale /workspace /bale-evidence

COPY docker/eval-requirements.txt /tmp/eval-requirements.txt
RUN python -m pip install --index-url "${PIP_INDEX_URL}" \
        --require-hashes -r /tmp/eval-requirements.txt \
    && rm -f /tmp/eval-requirements.txt

# evidence 通过 /bale-evidence 上的专用绑定挂载写出。
# harness 在执行前把宿主 evidence 路径映射到该前缀。
ENV BALE_EVAL_EVIDENCE=/bale-evidence

USER bale

CMD ["python", "-m", "pytest", "--version"]
