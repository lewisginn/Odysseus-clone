"""Optional container sandbox for the gates that run model-written code (roadmap item 2).

The tests gate and the MCP gate execute code the model wrote. By default
(``none``) they run as your user with secrets stripped and proxies pointed at a
dead port; that catches mistakes, not malice (see FORK_NOTES "Known limits").
With ``ODYSSEUS_SELFIMPROVE_SANDBOX=docker`` they run in a throwaway container:

* no network (``--network none``), all capabilities dropped, no new privileges;
* the worktree mounted read-only at /work, so code can't rewrite the files that
  get committed, and the main repo, your data dir and your home are not mounted;
* a tmpfs /tmp as the only writable place (home, the app's data dir, caches);
* a non-root uid (yours, or nobody), a pids limit, CPU and memory caps, and the wall-clock
  timeout enforced by removing the container.

The image is built once, by you, from ``docker/selfimprove-sandbox/Dockerfile``
(see ``scripts/selfimprove_build_sandbox.ps1``). A queue item never builds or
pulls anything. If the backend is ``docker`` and the image or Docker is
missing, items fail with a clear reason instead of quietly running unsandboxed.

Syntax checks (``py_compile``, ``node --check``, JSON) don't execute code and
stay on the host.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

BACKENDS = ("none", "docker")
DEFAULT_IMAGE = "odysseus-selfimprove-sandbox:latest"
WORKDIR = "/work"
NOBODY = "65534:65534"


class SandboxError(RuntimeError):
    pass


@dataclass
class SandboxConfig:
    backend: str = "none"
    image: str = DEFAULT_IMAGE
    docker: str = "docker"
    python: str = "python"            # interpreter inside the image
    cpus: float = 2.0
    pids: int = 256
    tmp_mb: int = 1024
    # Extra read-only bind mounts (host, container). Not settable from the
    # environment; used by tests to run against a locally assembled image.
    mounts: List[Tuple[str, str]] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "SandboxConfig":
        backend = (os.getenv("ODYSSEUS_SELFIMPROVE_SANDBOX") or "none").strip().lower()
        if backend not in BACKENDS:
            raise ValueError(f"ODYSSEUS_SELFIMPROVE_SANDBOX must be one of {', '.join(BACKENDS)} "
                             f"(got {backend!r})")
        image = (os.getenv("ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE") or DEFAULT_IMAGE).strip()
        return cls(backend=backend, image=image)

    @property
    def enabled(self) -> bool:
        return self.backend == "docker"


def container_user() -> str:
    """Run as your own uid on Linux/macOS, so the read-only worktree is readable
    whatever its permissions; as nobody if the app itself runs as root. Docker
    Desktop on Windows maps bind mounts itself, so nobody works there."""
    getuid = getattr(os, "getuid", None)
    if getuid is not None and getuid() != 0:
        return f"{getuid()}:{os.getgid()}"
    return NOBODY


def container_env() -> List[str]:
    """The only environment the container gets: nothing from the host."""
    env = {
        "HOME": "/tmp", "ODYSSEUS_DATA_DIR": "/tmp/odysseus-data", "ODYSSEUS_SANDBOX": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": WORKDIR, "PIP_NO_INDEX": "1",
        "npm_config_offline": "true", "XDG_CACHE_HOME": "/tmp/.cache", "MPLCONFIGDIR": "/tmp/.mpl",
    }
    out: List[str] = []
    for k, v in env.items():
        out += ["-e", f"{k}={v}"]
    return out


def docker_command(cmd: List[str], worktree: Path, *, name: str, memory_mb: int,
                   cfg: SandboxConfig, host_python: Optional[str] = None) -> List[str]:
    """``docker run`` arguments that execute ``cmd`` in /work inside the sandbox."""
    inner = list(cmd)
    if inner and host_python and inner[0] == host_python:
        inner[0] = cfg.python
    args = [cfg.docker, "run", "--rm", "--name", name,
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", container_user(),
            "--pids-limit", str(int(cfg.pids)), "--cpus", f"{cfg.cpus:g}",
            "--tmpfs", f"/tmp:rw,exec,nosuid,size={int(cfg.tmp_mb)}m",
            "--mount", f"type=bind,src={Path(worktree).resolve()},dst={WORKDIR},readonly",
            "-w", WORKDIR, "--stop-timeout", "2"]
    if memory_mb and memory_mb > 0:
        args += ["--memory", f"{int(memory_mb)}m", "--memory-swap", f"{int(memory_mb)}m"]
    for host, ctr in cfg.mounts:
        args += ["--mount", f"type=bind,src={host},dst={ctr},readonly"]
    args += container_env()
    args += ["--entrypoint", inner[0], cfg.image, *inner[1:]]
    return args


def container_name() -> str:
    return f"odysseus-si-{uuid.uuid4().hex[:12]}"


def run(cmd: List[str], worktree: Path, timeout: float, memory_mb: int, cfg: SandboxConfig,
        host_python: Optional[str] = None) -> subprocess.CompletedProcess:
    from src.selfimprove import procs

    name = container_name()
    args = docker_command(cmd, worktree, name=name, memory_mb=memory_mb, cfg=cfg, host_python=host_python)

    def _kill():
        subprocess.run([cfg.docker, "rm", "-f", name], capture_output=True, timeout=60)

    try:
        with procs.registered(_kill):
            return subprocess.run(args, capture_output=True, text=True, timeout=timeout + 30,
                                  stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, 124, _text(exc.stdout), f"timed out after {timeout:.0f}s")
    finally:
        # --rm cleans up a container that exited; this one may still be running.
        subprocess.run([cfg.docker, "rm", "-f", name], capture_output=True, timeout=60)


def _text(out) -> str:
    if isinstance(out, bytes):
        return out.decode("utf-8", "replace")
    return out or ""


def check_available(cfg: SandboxConfig) -> Optional[str]:
    """None if the sandbox can run; otherwise why not (said plainly, never worked around)."""
    if not cfg.enabled:
        return None
    try:
        proc = subprocess.run([cfg.docker, "image", "inspect", "--format", "{{.Id}}", cfg.image],
                              capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return f"the sandbox is set to docker but {cfg.docker!r} is not installed"
    except subprocess.TimeoutExpired:
        return "docker did not answer; is Docker Desktop running?"
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().lower()
        if "no such image" in err or "not found" in err:
            return (f"the sandbox image {cfg.image} is not built; run "
                    "scripts/selfimprove_build_sandbox.ps1 once")
        return f"docker is not usable: {(proc.stderr or proc.stdout).strip()[:300]}"
    return None


_status_cache: dict = {}
STATUS_TTL = 60.0


def status(cfg: Optional[SandboxConfig] = None, *, now: Optional[float] = None) -> dict:
    """What the UI shows: backend, image, and whether items can run. Cached briefly,
    since the Queue tab polls and a Docker check can take seconds."""
    import time
    cfg = cfg or SandboxConfig.from_env()
    now = time.monotonic() if now is None else now
    key = (cfg.backend, cfg.image, cfg.docker)
    hit = _status_cache.get(key)
    if hit and now - hit[0] < STATUS_TTL:
        return hit[1]
    problem = check_available(cfg)
    out = {"backend": cfg.backend, "image": cfg.image if cfg.enabled else "",
           "ready": problem is None, "problem": problem or ""}
    _status_cache[key] = (now, out)
    return out
