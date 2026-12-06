# Evaluation image: the ONLY environment allowed to judge task outcomes.
#
# This is deliberately separate from the deployment Dockerfile. The deployment
# image runs the harness service; this image contains a pinned Python/pytest
# toolchain used by BOTH the agent's run_tests tool and the oracle verifier.
# Using one image for both removes "agent self-test passed but oracle failed"
# environment drift.
#
# The base tag is overridable so CI can inject a registry digest:
#   docker build -f docker/eval.Dockerfile \
#     --build-arg BASE_IMAGE=python@sha256:<digest> -t bale-eval:ci .
# A digest-pinned base makes the image byte-reproducible; record the resulting
# repo digest in eval-image.ref and reference it as name@sha256:... at run time.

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

# Evidence is written through a dedicated bind mount at /bale-evidence.
# The harness maps host evidence paths to this prefix before exec.
ENV BALE_EVAL_EVIDENCE=/bale-evidence

USER bale

CMD ["python", "-m", "pytest", "--version"]
