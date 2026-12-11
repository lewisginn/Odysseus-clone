# Sandbox image for the Self-Improve queue (fork). The tests gate and the MCP
# gate run model-written code in throwaway containers from this image, with no
# network, a read-only worktree and a non-root user (src/selfimprove/sandbox.py).
#
# Build it once, from the repo root, with scripts/selfimprove_build_sandbox.ps1
# (Windows) or scripts/selfimprove_build_sandbox.sh. Rebuild after
# requirements.txt changes. Queue items never build or pull images.
#
# Same Python base as the app image (see ../../Dockerfile).
FROM python:3.14.9-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Node lets `node --test` suites run inside the sandbox too.
RUN apt-get update && apt-get install -y --no-install-recommends nodejs git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-dev.txt /tmp/req/
RUN python -m pip install -r /tmp/req/requirements.txt -r /tmp/req/requirements-dev.txt \
    && rm -rf /tmp/req

# The runner passes --user too; this is the fallback if someone runs it by hand.
USER 65534:65534
WORKDIR /work
