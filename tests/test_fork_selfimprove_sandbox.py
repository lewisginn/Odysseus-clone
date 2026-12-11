"""Fork roadmap 2: the Docker sandbox for gates that run model-written code.

The unit tests need no Docker. The integration tests run real containers and
are skipped when Docker isn't usable. They don't pull an image: they build an
empty one with ``docker import`` and bind-mount this machine's Python
read-only, so they work offline.
"""

import asyncio
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity
from src.selfimprove import proposals as P
from src.selfimprove import runner as RN
from src.selfimprove import sandbox as SB
from src.selfimprove.models import ensure_tables

SKILL = "resources/fork_skills/dev/sv-lint/SKILL.md"
GOOD_SKILL = "---\nname: sv-lint\ndescription: Lint SystemVerilog\n---\n\n## Procedure\n\n1. Lint.\n"
TEST_IMAGE = "odysseus-si-scratch:test"


# -- unit ---------------------------------------------------------------------

def test_from_env(monkeypatch):
    monkeypatch.delenv("ODYSSEUS_SELFIMPROVE_SANDBOX", raising=False)
    assert SB.SandboxConfig.from_env().backend == "none"
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_SANDBOX", " Docker ")
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_SANDBOX_IMAGE", "my/img:1")
    cfg = SB.SandboxConfig.from_env()
    assert cfg.enabled and cfg.image == "my/img:1"
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_SANDBOX", "chroot")
    with pytest.raises(ValueError, match="must be one of"):
        SB.SandboxConfig.from_env()


def test_docker_command_locks_the_container_down(tmp_path):
    cfg = SB.SandboxConfig(backend="docker", image="img:1", cpus=1.5, pids=64)
    args = SB.docker_command(["/venv/bin/python", "-m", "pytest", "-q", "tests/x.py"], tmp_path,
                             name="n1", memory_mb=2048, cfg=cfg, host_python="/venv/bin/python")
    joined = " ".join(args)
    for flag in ("--rm", "--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 f"--user {SB.container_user()}", "--pids-limit 64", "--cpus 1.5", "--memory 2048m", "--memory-swap 2048m",
                 f"type=bind,src={tmp_path.resolve()},dst=/work,readonly", "-w /work"):
        assert flag in joined, flag
    # the host interpreter is swapped for the image's, and runs as the entrypoint
    i = args.index("--entrypoint")
    assert args[i + 1:] == ["python", "img:1", "-m", "pytest", "-q", "tests/x.py"]
    # nothing from the host environment leaks in, secrets included
    env = [args[j + 1] for j, a in enumerate(args) if a == "-e"]
    assert all(e.split("=", 1)[0] in {
        "HOME", "ODYSSEUS_DATA_DIR", "ODYSSEUS_SANDBOX", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH",
        "PIP_NO_INDEX", "npm_config_offline", "XDG_CACHE_HOME", "MPLCONFIGDIR"} for e in env)
    assert "PYTHONPATH=/work" in env and "HOME=/tmp" in env
    no_mem = SB.docker_command(["node", "x.js"], tmp_path, name="n", memory_mb=0, cfg=cfg)
    assert "--memory" not in no_mem and no_mem[no_mem.index("--entrypoint") + 1] == "node"


def _fake_docker(tmp_path, stderr, code):
    script = tmp_path / "docker"
    script.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit {code}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.mark.skipif(os.name != "posix", reason="shell-script stand-in for docker")
def test_check_available_explains_what_is_missing(tmp_path):
    assert SB.check_available(SB.SandboxConfig()) is None              # backend none: nothing to check
    cfg = SB.SandboxConfig(backend="docker", docker=str(tmp_path / "nope"))
    assert "not installed" in SB.check_available(cfg)
    cfg.docker = _fake_docker(tmp_path, "Error: No such image: odysseus-selfimprove-sandbox:latest", 1)
    assert "is not built" in SB.check_available(cfg) and "selfimprove_build_sandbox" in SB.check_available(cfg)
    cfg.docker = _fake_docker(tmp_path, "Cannot connect to the Docker daemon", 1)
    assert SB.check_available(cfg).startswith("docker is not usable: Cannot connect")
    cfg.docker = _fake_docker(tmp_path, "", 0)
    assert SB.check_available(cfg) is None


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "tests").mkdir(parents=True)
    (r / "resources/fork_skills/dev").mkdir(parents=True)
    (r / "README.md").write_text("app\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=r, check=True,
                       capture_output=True)
    return r


@pytest.fixture
def store():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    yield P.ProposalStore(factory)
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


def _approved(store, files, plan, kind="skill", title="Sandboxed"):
    p = store.create(title=title, plan=plan, files=list(files), kind=kind)
    store.approve(p["id"])
    return p["id"]


def _impl(contents):
    async def implement(proposal, current):
        return dict(contents)
    return implement


async def _evals_pass(proposal, written):
    return RN.gate("evals", True, "ok")


@pytest.mark.skipif(os.name != "posix", reason="shell-script stand-in for docker")
def test_unavailable_sandbox_fails_the_item_instead_of_running_on_the_host(repo, tmp_path, store):
    cfg = RN.RunnerConfig(repo=repo, worktree_root=tmp_path / "wt", target_branch="selfimprove/integration",
                          item_timeout=60, test_timeout=60, memory_mb=0, python=sys.executable,
                          sandbox=SB.SandboxConfig(backend="docker",
                                                   docker=_fake_docker(tmp_path, "No such image: x", 1)))
    called = []

    async def implement(p, c):
        called.append(1)
        return {SKILL: GOOD_SKILL}

    pid = _approved(store, [SKILL], "1. Write the skill")
    res = asyncio.run(RN.run_item(pid, implement=implement, evaluate=_evals_pass, store=store, cfg=cfg))
    assert not res["ok"] and "sandbox unavailable" in res["reason"] and "not built" in res["reason"]
    assert not called                                         # nothing ran at all
    assert store.get(pid)["status"] == "failed"


# -- integration: real containers -----------------------------------------------

def _docker_ok() -> bool:
    if not shutil.which("docker") or os.name != "posix":
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_docker = pytest.mark.skipif(not _docker_ok(), reason="Docker is not usable here")


@pytest.fixture
def names(monkeypatch):
    """Record this test's container names (other workers may run containers too)."""
    made = []
    real = SB.container_name

    def tracked():
        made.append(real())
        return made[-1]

    monkeypatch.setattr(SB, "container_name", tracked)
    return made


def _leftovers(made):
    out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True).stdout
    return sorted(set(out.split()) & set(made))


@pytest.fixture(scope="module")
def scratch_image(tmp_path_factory):
    """An empty image; the host's Python and the app venv are bind-mounted read-only."""
    d = tmp_path_factory.mktemp("img")
    (d / "root").mkdir()
    subprocess.run(["tar", "-C", str(d / "root"), "-cf", str(d / "empty.tar"), "."], check=True)
    tag = f"{TEST_IMAGE}-{os.getpid()}"      # one per xdist worker: imports must not race
    subprocess.run(["docker", "import", str(d / "empty.tar"), tag], check=True, capture_output=True)
    yield tag
    subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)


def _sandbox(image):
    venv = Path(sys.prefix)
    mounts = [(p, p) for p in ("/usr", "/lib", "/lib64", "/bin") if Path(p).exists()]
    if not str(venv).startswith("/usr"):
        mounts.append((str(venv), str(venv)))
    return SB.SandboxConfig(backend="docker", image=image, python=sys.executable, mounts=mounts)


ISOLATION_TEST = r'''
import os, pathlib, socket
import pytest

def test_no_network():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 80), timeout=3)

def test_worktree_is_read_only():
    with pytest.raises(OSError):
        pathlib.Path("resources/fork_skills/dev/sv-lint/SKILL.md").write_text("tampered")

def test_home_is_a_throwaway_tmpfs():
    assert os.environ["HOME"] == "/tmp"
    pathlib.Path("/tmp/scratch.txt").write_text("ok")
    assert not pathlib.Path("/root").exists() or not os.access("/root", os.W_OK)

def test_runs_unprivileged_with_no_host_secrets():
    assert os.getuid() != 0
    assert not [k for k in os.environ if "TOKEN" in k or "KEY" in k]

def test_host_paths_are_not_mounted():
    assert not pathlib.Path(%(repo)r).exists()
'''


@needs_docker
def test_sandboxed_tests_gate_is_isolated(repo, tmp_path, store, scratch_image, names):
    test_file = "tests/test_fork_isolation.py"
    cfg = RN.RunnerConfig(repo=repo, worktree_root=tmp_path / "wt", target_branch="selfimprove/integration",
                          item_timeout=300, test_timeout=240, memory_mb=1024, python=sys.executable,
                          extra_tests=[test_file], sandbox=_sandbox(scratch_image))
    content = ISOLATION_TEST % {"repo": str(repo)}
    pid = _approved(store, [SKILL, test_file],
                    "1. Write the skill and an isolation test (network, socket) that touches "
                    f"/tmp/scratch.txt, /root and {repo}")
    res = asyncio.run(RN.run_item(pid, implement=_impl({SKILL: GOOD_SKILL, test_file: content}),
                                  evaluate=_evals_pass, store=store, cfg=cfg))
    assert any(g["name"] == "tests" for g in res["gates"]), res
    tests = next(g for g in res["gates"] if g["name"] == "tests")
    assert tests["ok"], tests["detail"]["output"]
    assert "5 passed" in tests["detail"]["output"]
    assert res["ok"] and res["merged"]
    assert names and _leftovers(names) == []


@needs_docker
def test_sandbox_timeout_kills_the_container(tmp_path, scratch_image, names):
    tmp_path.chmod(0o755)
    (tmp_path / "spin.py").write_text("while True:\n    pass\n")
    proc = SB.run([sys.executable, "spin.py"], tmp_path, timeout=3, memory_mb=256,
                  cfg=_sandbox(scratch_image), host_python=sys.executable)
    assert proc.returncode == 124 and "timed out after 3s" in proc.stderr, (proc.returncode, proc.stderr[-500:])
    assert names and _leftovers(names) == []


@needs_docker
def test_mcp_gate_runs_in_the_sandbox(repo, tmp_path, store, scratch_image):
    server = '''import asyncio, socket
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

server = Server("fork-net")


@server.list_tools()
async def list_tools():
    return [Tool(name="can_reach", description="Try to reach the internet.",
                 inputSchema={"type": "object", "properties": {}})]


@server.call_tool()
async def call_tool(name, arguments):
    try:
        socket.create_connection(("1.1.1.1", 80), timeout=3)
        return [TextContent(type="text", text="reachable")]
    except OSError:
        return [TextContent(type="text", text="offline")]


async def run():
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(run())
'''
    f = "mcp_servers/fork_net/server.py"
    plan = ('1. Write a server that tries a network socket\n```checks\n'
            '[{"id": "offline", "tool": "can_reach", "checks": [{"type": "contains", "value": "offline"}]}]\n```')
    cfg = RN.RunnerConfig(repo=repo, worktree_root=tmp_path / "wt", target_branch="selfimprove/integration",
                          item_timeout=300, test_timeout=240, memory_mb=1024, python=sys.executable,
                          sandbox=_sandbox(scratch_image))
    pid = _approved(store, [f], plan, kind="mcp", title="Net MCP")
    res = asyncio.run(RN.run_item(pid, implement=_impl({f: server}), evaluate=_evals_pass, store=store, cfg=cfg))
    mcp = next(g for g in res["gates"] if g["name"] == "mcp")
    assert mcp["ok"], mcp["detail"]
    assert mcp["detail"] == "1 tool(s): can_reach; 1 acceptance check(s) passed"


def test_container_user(monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 1000, raising=False)
    assert SB.container_user() == "1000:1000"
    monkeypatch.setattr(os, "getuid", lambda: 0, raising=False)
    assert SB.container_user() == SB.NOBODY
    monkeypatch.delattr(os, "getuid", raising=False)
    assert SB.container_user() == SB.NOBODY


def test_status_is_cached_and_reports_problems(tmp_path, monkeypatch):
    SB._status_cache.clear()
    assert SB.status(SB.SandboxConfig(), now=0) == {"backend": "none", "image": "", "ready": True, "problem": ""}
    calls = []
    monkeypatch.setattr(SB, "check_available", lambda cfg: calls.append(1) or "image missing")
    cfg = SB.SandboxConfig(backend="docker", image="i:1")
    s = SB.status(cfg, now=100)
    assert s == {"backend": "docker", "image": "i:1", "ready": False, "problem": "image missing"}
    SB.status(cfg, now=130)
    assert len(calls) == 1                      # cached
    SB.status(cfg, now=100 + SB.STATUS_TTL + 1)
    assert len(calls) == 2
    SB._status_cache.clear()


SMOKE_APP = '''import os, socket
from http.server import BaseHTTPRequestHandler, HTTPServer


def online():
    try:
        socket.create_connection(("1.1.1.1", 80), timeout=2)
        return True
    except OSError:
        return False


OFFLINE = not online()


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        # Healthy only when sandboxed: no network and a read-only checkout.
        try:
            open("written.txt", "w")
            writable = True
        except OSError:
            writable = False
        self.send_response(200 if OFFLINE and not writable else 500)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", int(os.environ["APP_PORT"])), H).serve_forever()
'''


@needs_docker
def test_core_smoke_boot_runs_in_the_sandbox(repo, tmp_path, store, scratch_image, names):
    cfg = RN.RunnerConfig(repo=repo, worktree_root=tmp_path / "wt", target_branch="selfimprove/integration",
                          item_timeout=300, test_timeout=240, memory_mb=1024, python=sys.executable,
                          sandbox=_sandbox(scratch_image))
    pid = _approved(store, ["app.py"], "1. Write app.py: an http.server on 127.0.0.1 (network, socket, "
                    "reads os.environ)", kind="core", title="Sandboxed app")
    res = asyncio.run(RN.run_item(pid, implement=_impl({"app.py": SMOKE_APP}), evaluate=_evals_pass,
                                  store=store, cfg=cfg))
    smoke = next(g for g in res["gates"] if g["name"] == "smoke")
    assert smoke["ok"], smoke["detail"]
    assert res["ok"] and names and _leftovers(names) == []
