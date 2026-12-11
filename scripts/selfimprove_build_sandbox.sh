#!/usr/bin/env bash
# Build the Self-Improve sandbox image (fork). Run from anywhere:
#   scripts/selfimprove_build_sandbox.sh
# Then set ODYSSEUS_SELFIMPROVE_SANDBOX=docker in .env and restart Odysseus.
set -euo pipefail
image="${1:-${ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE:-odysseus-selfimprove-sandbox:latest}}"
root="$(cd "$(dirname "$0")/.." && pwd)"
command -v docker >/dev/null || { echo "docker was not found" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running" >&2; exit 1; }
echo "Building $image ..."
docker build -t "$image" -f "$root/docker/selfimprove-sandbox/Dockerfile" "$root"
echo "Checking the sandbox: no network, read-only, non-root ..."
docker run --rm --network none --read-only --user 65534:65534 --entrypoint python "$image" -c "
import socket, os, pytest, mcp
print('uid', os.getuid())
try:
    socket.create_connection(('1.1.1.1', 80), timeout=3)
    raise SystemExit('network is reachable: the sandbox is not isolated')
except OSError:
    print('network blocked')"
echo
echo "Done. Add ODYSSEUS_SELFIMPROVE_SANDBOX=docker to .env and restart Odysseus."
