"""Queue runner: carry out approved proposals one at a time, unattended and gated.

For each approved, unheld item, in queue order:

1. **Re-verify the approval.** The plan, files and kind are hashed at approval;
   if anything changed since, the item fails without running.
2. **Isolate.** Create a git worktree on a new branch ``selfimprove/<id>`` from
   the integration branch (``selfimprove/integration`` by default). The running
   checkout is never touched.
3. **Implement.** The model writes the complete contents of each approved file,
   one file per call. It has no tools: it can't run commands, install
   packages or reach the network. The only file access is reading and writing
   the approved files.
4. **Gate**, in order, stopping at the first failure:
   ``policy`` (only approved files changed; no installs, no unnamed hosts,
   no new dependencies; see ``policy.py``), ``syntax`` (py_compile,
   ``node --check``, JSON, SKILL.md frontmatter), ``tests`` (the relevant
   slice of the existing suite, run in the worktree with secrets stripped from
   the environment, a time limit and, on POSIX, CPU and memory limits),
   ``evals`` (for prompt-visible changes such as skills: the instruction eval
   harness with the new skill in context must not regress).
5. **Commit** the approved files on the item branch, pass or fail, so you can
   inspect what was produced.
6. **Merge** only if every gate passed: a fast-forward of the integration branch,
   compare-and-swap so a concurrent change is never overwritten. Merging the
   integration branch into the branch you run stays your call.

Whatever happens, the worktree directory is removed, the item is marked
``done`` or ``failed`` with a per-gate report, every step goes to the activity
log, and the queue moves on.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from src.selfimprove import activity
from src.selfimprove import sandbox as sandbox_mod
from src.selfimprove import procs as procs_mod
from src.selfimprove.policy import check_change
from src.selfimprove.sandbox import SandboxConfig
from src.selfimprove.proposals import ProposalError, ProposalStore, approval_hash, get_proposal_store

REPO_ROOT = Path(__file__).resolve().parents[2]

Implement = Callable[[Dict[str, Any], Dict[str, Optional[str]]], Awaitable[Dict[str, str]]]
Evaluate = Callable[[Dict[str, Any], Dict[str, str]], Awaitable[Dict[str, Any]]]

TESTS_BY_KIND = {
    "skill": ["tests/test_fork_selfimprove_skills.py", "tests/test_builtin_skills*.py",
              "tests/test_skill_format*.py", "tests/test_skill_frontmatter*.py"],
    "mcp": ["tests/test_mcp_manager.py", "tests/test_mcp_common_truncate.py",
            "tests/test_mcp_dependency_compatibility.py"],
    "config": ["tests/test_fork_selfimprove_*.py"],
    "core": [],
}
MAX_TEST_FILES = 40
_SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|AUTH)", re.I)
_SAFE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")   # no leading '-': not a git option


class RunnerError(RuntimeError):
    pass


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        raise ValueError(f"{name} must be a number (got {raw!r})") from None


def _default_worktree_root() -> Path:
    from src.constants import DATA_DIR
    return Path(DATA_DIR) / "selfimprove" / "wt"


@dataclass
class RunnerConfig:
    repo: Path = REPO_ROOT
    worktree_root: Optional[Path] = None
    target_branch: str = ""
    item_timeout: float = 0
    test_timeout: float = 0
    memory_mb: int = 0
    extra_tests: List[str] = field(default_factory=list)
    max_file_bytes: int = 200_000
    python: str = sys.executable
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)

    @classmethod
    def from_env(cls, **over) -> "RunnerConfig":
        cfg = cls(
            worktree_root=Path(os.getenv("ODYSSEUS_SELFIMPROVE_WORKTREE_DIR") or _default_worktree_root()),
            target_branch=os.getenv("ODYSSEUS_SELFIMPROVE_TARGET_BRANCH", "").strip()
            or "selfimprove/integration",
            item_timeout=_env_float("ODYSSEUS_SELFIMPROVE_ITEM_TIMEOUT", 1800),
            test_timeout=_env_float("ODYSSEUS_SELFIMPROVE_TEST_TIMEOUT", 900),
            memory_mb=int(_env_float("ODYSSEUS_SELFIMPROVE_MEMORY_MB", 4096)),
            extra_tests=os.getenv("ODYSSEUS_SELFIMPROVE_TESTS", "").split(),
            sandbox=SandboxConfig.from_env(),
        )
        for k, v in over.items():
            setattr(cfg, k, v)
        b = cfg.target_branch
        if (not _SAFE_BRANCH.match(b) or ".." in b or "//" in b or b.endswith(("/", ".", ".lock"))
                or "/." in b):
            raise ValueError(f"bad target branch {cfg.target_branch!r}")
        return cfg


# --- git -------------------------------------------------------------------

_NO_HOOKS_DIR = Path(tempfile.gettempdir()) / "odysseus-selfimprove-nohooks"


def _safe_git_flags() -> List[str]:
    """Overrides on every runner git call: no fsmonitor command, no hooks. Code run by
    the gates could otherwise plant either in a config git reads, and the runner's own
    git status/add/commit would execute it."""
    _NO_HOOKS_DIR.mkdir(exist_ok=True)
    return ["-c", "core.fsmonitor=false", "-c", f"core.hooksPath={_NO_HOOKS_DIR}"]


def git(args: List[str], cwd: Path, *, check: bool = True, timeout: float = 120,
        strip: bool = True) -> str:
    proc = subprocess.run(["git", *_safe_git_flags(), *args], cwd=str(cwd), capture_output=True, text=True,
                          timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if check and proc.returncode != 0:
        raise RunnerError(f"git {' '.join(args[:2])} failed: {(proc.stderr or proc.stdout).strip()[:500]}")
    return proc.stdout.strip() if strip else proc.stdout


def changed_paths(wt: Path) -> List[str]:
    """Every path git sees as changed or new in the worktree, renames as both sides.

    Uses NUL-separated porcelain output, unstripped: the status columns can start
    with a space (" M path"), and paths may contain spaces or quotes.
    """
    out = git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], wt, strip=False)
    entries = out.split("\0")
    paths: List[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        paths.append(path)
        if "R" in status or "C" in status:   # -z puts the source path in the next entry
            if i < len(entries) and entries[i]:
                paths.append(entries[i])
            i += 1
    return paths


def _checked_out_branches(repo: Path) -> List[str]:
    out = git(["worktree", "list", "--porcelain"], repo)
    return [line.split(" ", 1)[1].removeprefix("refs/heads/")
            for line in out.splitlines() if line.startswith("branch ")]


def ensure_target_branch(cfg: RunnerConfig) -> str:
    """Create the integration branch from HEAD if needed; return its commit."""
    if git(["rev-parse", "--is-inside-work-tree"], cfg.repo, check=False) != "true":
        raise RunnerError("the app is not running from a git checkout; the queue needs one")
    ref = f"refs/heads/{cfg.target_branch}"
    sha = git(["rev-parse", "--verify", "--quiet", ref], cfg.repo, check=False)
    if not sha:
        git(["branch", cfg.target_branch, "HEAD"], cfg.repo)
        sha = git(["rev-parse", ref], cfg.repo)
        activity.log("queue.branch", f"Created integration branch {cfg.target_branch} from HEAD")
    else:
        head = git(["rev-parse", "HEAD"], cfg.repo)
        behind = sha != head and subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, head], cwd=str(cfg.repo),
            capture_output=True).returncode == 0
        if behind:
            # Nothing unmerged on it: catch up with what you run, so items are built and
            # tested against current code. A diverged branch is left alone.
            git(["update-ref", ref, head, sha], cfg.repo)
            activity.log("queue.branch", f"Fast-forwarded {cfg.target_branch} to HEAD ({head[:10]})")
            sha = head
    if cfg.target_branch in _checked_out_branches(cfg.repo):
        raise RunnerError(f"{cfg.target_branch} is checked out; the queue only merges into a branch "
                          "nobody has checked out (set ODYSSEUS_SELFIMPROVE_TARGET_BRANCH)")
    return sha


# --- sandboxed subprocesses --------------------------------------------------

def sandbox_env(worktree: Path) -> Dict[str, str]:
    """Environment for gate subprocesses: no secrets, no proxy-able network, own data dir."""
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    dead = "http://127.0.0.1:9"
    env.update({
        "HTTP_PROXY": dead, "HTTPS_PROXY": dead, "http_proxy": dead, "https_proxy": dead,
        "ALL_PROXY": dead, "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1",
        "PIP_NO_INDEX": "1", "npm_config_offline": "true",
        "ODYSSEUS_DATA_DIR": str(worktree / ".sandbox-data"),
        "ODYSSEUS_SANDBOX": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(worktree),
    })
    return env


def _limits(cpu_seconds: float, memory_mb: int):
    if os.name != "posix":
        return None  # Windows: wall-clock timeout only (see FORK_NOTES.md)

    def apply():
        import resource
        cpu = max(1, int(cpu_seconds))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
        if memory_mb > 0:
            mem = memory_mb * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            except (ValueError, OSError):
                pass
    return apply


def run_limited(cmd: List[str], cwd: Path, timeout: float, memory_mb: int,
                sandbox: Optional[SandboxConfig] = None,
                host_python: Optional[str] = None) -> subprocess.CompletedProcess:
    """Run a gate command: in the container sandbox if one is configured, else on the host."""
    if sandbox is not None and sandbox.enabled:
        return sandbox_mod.run(cmd, cwd, timeout, memory_mb, sandbox, host_python=host_python)
    return run_tree(cmd, cwd, sandbox_env(cwd), timeout, preexec=_limits(timeout, memory_mb))


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the process and everything it started.

    ``subprocess.run`` kills only the direct child on timeout and then waits
    for the output pipes, which a surviving grandchild (a test that spawned a
    server, say) keeps open forever. The child runs in its own process group /
    session, so the whole tree can go.
    """
    try:
        if os.name == "posix":
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_tree(cmd: List[str], cwd: Path, env: Dict[str, str], timeout: float,
             preexec=None) -> subprocess.CompletedProcess:
    """``subprocess.run`` with a timeout that ends the whole process tree."""
    kwargs: Dict[str, Any] = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
        if preexec is not None:
            kwargs["preexec_fn"] = preexec
    else:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", **kwargs)
    with procs_mod.registered(lambda: _kill_tree(proc)):
        return _finish(proc, cmd, timeout)


def _finish(proc: subprocess.Popen, cmd: List[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:   # pipes still held: give up on the output
            out, err = "", ""
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except OSError:
                    pass
        return subprocess.CompletedProcess(cmd, 124, out or "", f"timed out after {timeout:.0f}s")
    if os.name == "posix":
        # A clean exit can still leave background children in the group.
        try:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    return subprocess.CompletedProcess(cmd, proc.returncode, out or "", err or "")


def _tail(text: str, n: int = 1500) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else "…" + text[-n:]


# --- gates -------------------------------------------------------------------

def gate(name: str, ok: bool, detail: Any = "") -> Dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def syntax_gate(wt: Path, files: List[str], cfg: RunnerConfig) -> Dict[str, Any]:
    from services.memory.skill_format import parse_frontmatter

    problems = []
    py = [f for f in files if f.endswith(".py")]
    if py:
        proc = run_limited([cfg.python, "-m", "py_compile", *py], wt, 120, cfg.memory_mb)
        if proc.returncode != 0:
            problems.append(_tail(proc.stderr or proc.stdout))
    js = [f for f in files if f.endswith((".js", ".mjs"))]
    node = shutil.which("node")
    for f in js:
        if not node:
            problems.append(f"{f}: node is not installed, so JavaScript can't be checked")
            break
        proc = run_limited([node, "--check", f], wt, 60, cfg.memory_mb)
        if proc.returncode != 0:
            problems.append(f"{f}: {_tail(proc.stderr, 600)}")
    for f in files:
        text = (wt / f).read_text(encoding="utf-8")
        if f.endswith(".json"):
            try:
                json.loads(text)
            except ValueError as exc:
                problems.append(f"{f}: invalid JSON ({exc})")
        if Path(f).name == "SKILL.md":
            fm, body = parse_frontmatter(text)
            folder = Path(f).parent.name
            if not fm.get("name") or not fm.get("description"):
                problems.append(f"{f}: frontmatter needs name and description")
            elif fm["name"] != folder:
                problems.append(f"{f}: frontmatter name {fm['name']!r} must match folder {folder!r}")
            if not body.strip():
                problems.append(f"{f}: empty skill body")
    return gate("syntax", not problems, problems or "ok")


def select_tests(wt: Path, proposal: Dict[str, Any], extra: List[str]) -> List[str]:
    picked: List[str] = []

    def add(rel: str):
        if rel not in picked and (wt / rel).is_file():
            picked.append(rel)

    for f in proposal["files"]:
        if f.startswith("tests/") and Path(f).name.startswith("test_") and f.endswith(".py"):
            add(f)
    patterns = list(TESTS_BY_KIND.get(proposal["kind"], []))
    if proposal["kind"] == "core":
        for f in proposal["files"]:
            if f.endswith(".py") and not f.startswith("tests/"):
                patterns.append(f"tests/test_{Path(f).stem}*.py")
    for pattern in patterns:
        for p in sorted(wt.glob(pattern)):
            add(p.relative_to(wt).as_posix())
    for e in extra:
        add(e)
    return picked[:MAX_TEST_FILES]


def tests_gate(wt: Path, proposal: Dict[str, Any], cfg: RunnerConfig) -> Dict[str, Any]:
    targets = select_tests(wt, proposal, cfg.extra_tests)
    if not targets:
        return gate("tests", True, "no relevant existing tests for these files")
    cmd = [cfg.python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *targets]
    proc = run_limited(cmd, wt, cfg.test_timeout, cfg.memory_mb, cfg.sandbox, cfg.python)
    detail = {"targets": targets, "exit": proc.returncode, "output": _tail(proc.stdout + proc.stderr)}
    return gate("tests", proc.returncode == 0, detail)


# --- MCP smoke gate ----------------------------------------------------------

# Run by ``python -c`` in the sandbox: start the server over stdio with the
# official client, do the MCP handshake, list tools, print them as JSON.
_MCP_DRIVER = r"""
import asyncio, json, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main(entry):
    params = StdioServerParameters(command=sys.executable, args=[entry], env=dict(os.environ), cwd=os.getcwd())
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            out = {"tools": [{"name": t.name, "description": t.description or "",
                              "inputSchema": t.inputSchema} for t in tools], "calls": []}
            for c in json.loads(sys.argv[3]) if len(sys.argv) > 3 else []:
                try:
                    res = await asyncio.wait_for(s.call_tool(c["tool"], c["arguments"]), float(sys.argv[4]))
                    text = "\n".join(getattr(b, "text", "") for b in res.content if getattr(b, "text", None))
                    out["calls"].append({"id": c["id"], "is_error": bool(res.isError), "text": text[:20000]})
                except BaseException as exc:  # noqa: BLE001 - report, never crash the driver
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                    out["calls"].append({"id": c["id"], "error": f"{type(exc).__name__}: {exc}"[:500]})
            print(json.dumps(out))

asyncio.run(asyncio.wait_for(main(sys.argv[1]), float(sys.argv[2])))
"""
_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL_CALL_TIMEOUT = 20.0   # seconds per acceptance tool call


def mcp_entry(files: List[str]) -> Optional[str]:
    py = [f for f in files if f.startswith("mcp_servers/fork_") and f.endswith(".py")]
    for f in py:
        if Path(f).name in ("server.py", "__main__.py"):
            return f
    return py[0] if len(py) == 1 else None


def check_tools(tools: List[Dict[str, Any]]) -> List[str]:
    problems = []
    if not tools:
        problems.append("the server lists no tools")
    names = [t.get("name", "") for t in tools]
    for n in names:
        if not _TOOL_NAME_RE.match(n):
            problems.append(f"bad tool name {n!r}")
    if len(set(names)) != len(names):
        problems.append("duplicate tool names")
    try:
        from jsonschema import Draft202012Validator
    except Exception:  # pragma: no cover - jsonschema ships with the app
        Draft202012Validator = None
    for t in tools:
        schema = t.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            problems.append(f"{t.get('name')}: inputSchema must be a JSON Schema object")
            continue
        if Draft202012Validator is not None:
            try:
                Draft202012Validator.check_schema(schema)
            except Exception as exc:
                problems.append(f"{t.get('name')}: invalid inputSchema ({str(exc).splitlines()[0][:200]})")
        if not (t.get("description") or "").strip():
            problems.append(f"{t.get('name')}: no description (the agent can't tell when to use it)")
    return problems


def mcp_gate(wt: Path, proposal: Dict[str, Any], cfg: RunnerConfig, timeout: float = 60) -> Dict[str, Any]:
    entry = mcp_entry(proposal["files"])
    if not entry:
        return gate("mcp", False, "no server entry point: add mcp_servers/fork_<name>/server.py to the plan")
    from src.selfimprove import acceptance
    tool_checks = acceptance.parse(proposal.get("plan", "")).tools
    calls = json.dumps([tc.as_call() for tc in tool_checks])
    total = timeout + TOOL_CALL_TIMEOUT * len(tool_checks)
    proc = run_limited([cfg.python, "-c", _MCP_DRIVER, entry, str(total), calls, str(TOOL_CALL_TIMEOUT)],
                       wt, total + 15, cfg.memory_mb, cfg.sandbox, cfg.python)
    if proc.returncode != 0:
        return gate("mcp", False, {"output": _tail(proc.stderr or proc.stdout)})
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        tools = out["tools"]
    except (ValueError, KeyError, IndexError):
        return gate("mcp", False, {"output": "server did not complete the MCP handshake\n" + _tail(proc.stdout)})
    problems = check_tools(tools)
    names = {t["name"] for t in tools}
    problems += [f"{tc.id}: the server has no tool {tc.tool!r}" for tc in tool_checks if tc.tool not in names]
    if not problems:
        problems += acceptance.judge_tool_results(tool_checks, out.get("calls", []))
    summary = f"{len(tools)} tool(s): " + ", ".join(t["name"] for t in tools)
    if tool_checks and not problems:
        summary += f"; {len(tool_checks)} acceptance check(s) passed"
    detail: Any = problems or summary
    return gate("mcp", not problems, detail)


# --- core smoke boot ---------------------------------------------------------

# Run by ``python -c`` in the worktree (in the sandbox if one is set): boot the
# app on a free loopback port with auth on and a throwaway data dir, wait for
# /api/health, then GET a few routes. Any 5xx, an early exit or no health in
# time fails. Prints one JSON line.
_SMOKE_DRIVER = r"""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

boot_timeout = float(sys.argv[1])
paths = json.loads(sys.argv[2])
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
data = tempfile.mkdtemp(prefix="odysseus-smoke-")
env = dict(os.environ, APP_BIND="127.0.0.1", APP_PORT=str(port), AUTH_ENABLED="true",
           LOCALHOST_BYPASS="false", ODYSSEUS_DATA_DIR=data, NO_PROXY="*", no_proxy="*")
log = open(os.path.join(data, "app.log"), "w")
proc = subprocess.Popen([sys.executable, "app.py"], env=env, stdout=log, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def get(path):
    try:
        with opener.open("http://127.0.0.1:%d%s" % (port, path), timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:
        return "error: %s" % (e,)

out = {"port": port, "results": {}}
try:
    deadline = time.time() + boot_timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out["error"] = "the app exited during startup (code %s)" % proc.returncode
            break
        if get("/api/health") == 200:
            out["boot_s"] = round(boot_timeout - (deadline - time.time()), 1)
            break
        time.sleep(0.5)
    else:
        out["error"] = "no healthy /api/health within %ds" % boot_timeout
    if "error" not in out:
        for p in paths:
            out["results"][p] = get(p)
        if proc.poll() is not None:
            out["error"] = "the app exited while serving (code %s)" % proc.returncode
finally:
    proc.terminate()
    try:
        proc.wait(10)
    except Exception:
        proc.kill()
    log.close()
    with open(os.path.join(data, "app.log"), encoding="utf-8", errors="replace") as f:
        out["log_tail"] = f.read()[-2000:]
    shutil.rmtree(data, ignore_errors=True)
print(json.dumps(out))
"""
SMOKE_PATHS = ["/api/health", "/api/ready", "/", "/api/version", "/api/selfimprove/queue"]
SMOKE_BOOT_TIMEOUT = 120.0


def judge_smoke(out: Dict[str, Any]) -> List[str]:
    """Problems in a smoke run: startup failure, or a 5xx / dead route."""
    if out.get("error"):
        return [out["error"]]
    problems = []
    for path, code in (out.get("results") or {}).items():
        if not isinstance(code, int):
            problems.append(f"GET {path}: {code}")
        elif code >= 500:
            problems.append(f"GET {path} returned {code}")
    return problems


def smoke_gate(wt: Path, proposal: Dict[str, Any], cfg: RunnerConfig) -> Dict[str, Any]:
    paths = json.dumps(SMOKE_PATHS)
    proc = run_limited([cfg.python, "-c", _SMOKE_DRIVER, str(SMOKE_BOOT_TIMEOUT), paths], wt,
                       SMOKE_BOOT_TIMEOUT + 90, cfg.memory_mb, cfg.sandbox, cfg.python)
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return gate("smoke", False, {"output": _tail(proc.stderr or proc.stdout)})
    problems = judge_smoke(out)
    if problems:
        return gate("smoke", False, {"problems": problems, "log": _tail(out.get("log_tail", ""), 1500)})
    codes = ", ".join(f"{p} {c}" for p, c in out["results"].items())
    return gate("smoke", True, f"booted in {out.get('boot_s')}s; {codes}")


# --- the model as implementer ------------------------------------------------

_IMPL_SYSTEM = (
    "You implement one file of an approved change to the Odysseus app (a self-hosted AI "
    "workspace). Output ONLY the complete contents of the requested file: no commentary, no "
    "markdown code fences. Do exactly what the plan says and nothing more. Never add package "
    "installs, network calls to hosts the plan does not name, or changes to other files."
)
_FENCE_RE = re.compile(r"^\s*```[\w.+-]*\n(.*?)\n```\s*$", re.S)

KIND_EXAMPLES = {
    "skill": "resources/skills/research/web-research-fallback/SKILL.md",
    "mcp": "mcp_servers/memory_server.py",
}


_CHATTER_RE = re.compile(
    r"^(?:sure|okay|ok|certainly|of course|here(?:'s| is| are)|below is|the (?:complete|full|updated))\b.*$",
    re.I)
_FENCE_LINE_RE = re.compile(r"^\s*```[\w.+-]*\s*$")


def strip_fences(text: str, path: str = "") -> str:
    """Reduce a model reply to just the file: drop <think>, leading chatter
    ("Here is the file:"), an outer code fence and commentary after it."""
    text = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.S).strip("\n")
    lines = text.split("\n")
    # Drop up to three lines of lead-in chatter, but only when the file itself
    # clearly starts after them (a fence, or SKILL.md front matter): a real
    # file may begin "ok = 1" or "Okay, ..." and must not lose that line.
    rest, dropped = list(lines), 0
    while rest and dropped < 3 and (not rest[0].strip() or _CHATTER_RE.match(rest[0].strip())):
        rest.pop(0)
        dropped += 1
    if dropped and rest and (
            _FENCE_LINE_RE.match(rest[0])
            or (Path(path).name == "SKILL.md" and rest[0].strip() == "---")):
        lines = rest
    if lines and _FENCE_LINE_RE.match(lines[0]):
        closes = [i for i, line in enumerate(lines) if i > 0 and line.strip() == "```"]
        if closes:
            # The last bare fence closes the outer block, so fences inside a
            # markdown file survive; anything after it is commentary.
            lines = lines[1:closes[-1]]
    if Path(path).name == "SKILL.md" and lines and lines[0].strip() != "---":
        head = [i for i, line in enumerate(lines[:6]) if line.strip() == "---"]
        if head:
            lines = lines[head[0]:]
    return "\n".join(lines).rstrip() + "\n"


def precheck(path: str, text: str) -> Optional[str]:
    """Cheap in-process check of one file (parse only, nothing is executed)."""
    from services.memory.skill_format import parse_frontmatter

    if path.endswith(".py"):
        try:
            compile(text, path, "exec", dont_inherit=True)
        except SyntaxError as exc:
            return f"SyntaxError: {exc.msg} (line {exc.lineno})"
    elif path.endswith(".json"):
        try:
            json.loads(text)
        except ValueError as exc:
            return f"invalid JSON: {exc}"
    elif Path(path).name == "SKILL.md":
        fm, body = parse_frontmatter(text)
        folder = Path(path).parent.name
        if fm.get("name") != folder or not fm.get("description"):
            return (f"SKILL.md must start with '---' frontmatter containing name: {folder} "
                    "and description:, then '---', then the body")
        if not body.strip():
            return "SKILL.md has no body after the frontmatter"
    return None


def build_impl_messages(proposal: Dict[str, Any], path: str, current: Optional[str],
                        written: Dict[str, str], example: Optional[str]) -> List[Dict[str, str]]:
    parts = [f"# Approved change: {proposal['title']}", f"Kind: {proposal['kind']}",
             f"## Why\n{proposal.get('summary') or '-'}", f"## Plan\n{proposal['plan']}",
             "## Files in this change\n" + "\n".join(f"- {f}" for f in proposal["files"])]
    if example:
        parts.append(f"## Format reference (an existing file of this kind)\n{example[:4000]}")
    for other, text in written.items():
        parts.append(f"## Already written in this change: {other}\n{text[:3000]}")
    parts.append(f"## Current contents of {path}\n" + (current if current is not None else "(new file)"))
    parts.append(f"Write the complete new contents of {path} now.")
    return [{"role": "system", "content": _IMPL_SYSTEM}, {"role": "user", "content": "\n\n".join(parts)}]


# Whole-file rewrites only work if the file fits the background model's context
# and its reply limit (max_tokens below, ~4 characters a token). Past this, the
# model sees a cut-off file or returns one, so the item fails up front instead.
IMPL_MAX_CURRENT_CHARS = 12_000
# Output budget per file. Code runs about 3 characters a token, and an edit can
# grow the file, so give twice the current size in tokens' worth of room. A
# reply cut off at the cap can still pass the syntax gate for Markdown, so the
# cap must comfortably exceed any file the implementer accepts.
IMPL_MIN_TOKENS = 3000
IMPL_MAX_TOKENS = 8000


def impl_max_tokens(current: Optional[str]) -> int:
    return max(IMPL_MIN_TOKENS, min(IMPL_MAX_TOKENS, len(current or "") * 2 // 3 + 2500))
# An edit that comes back under half the original length is most likely a reply
# that ran out of tokens, not a deliberate cut.
SHRINK_RATIO = 0.5
SHRINK_MIN_CHARS = 2_000


def check_rewrite_sizes(current: Dict[str, Optional[str]], written: Dict[str, str],
                        plan: str = "") -> List[str]:
    """Edits that look truncated. A plan that says it removes or shortens is trusted."""
    if re.search(r"\b(remove|delete|shorten|trim|cut|drop|strip out)\b", plan or "", re.I):
        return []
    problems = []
    for path, text in written.items():
        before = current.get(path)
        if before and len(before) >= SHRINK_MIN_CHARS and len(text) < SHRINK_RATIO * len(before):
            problems.append(f"{path} went from {len(before)} to {len(text)} characters; the reply "
                            "looks cut off (a plan that removes code should say so)")
    return problems


def model_implementer(owner: Optional[str] = None, repo: Path = REPO_ROOT) -> Implement:
    from src.selfimprove.rewrite import model_complete

    complete = model_complete(owner, max_tokens=IMPL_MAX_TOKENS, job="implement")

    async def implement(proposal, current):
        example_path = KIND_EXAMPLES.get(proposal["kind"])
        example = None
        if example_path and (repo / example_path).is_file():
            example = (repo / example_path).read_text(encoding="utf-8", errors="replace")
        written: Dict[str, str] = {}
        too_big = [f"{p} ({len(t)} characters)" for p, t in current.items()
                   if t is not None and len(t) > IMPL_MAX_CURRENT_CHARS]
        if too_big:
            raise RunnerError("too large for a whole-file rewrite by the background model "
                              f"(limit {IMPL_MAX_CURRENT_CHARS} characters): {', '.join(too_big)}. "
                              "Split the change into a new file, or make it by hand.")
        for path in proposal["files"]:
            messages = build_impl_messages(proposal, path, current.get(path), written, example)
            budget = impl_max_tokens(current.get(path))
            text = strip_fences(await complete(messages, max_tokens=budget), path)
            problem = precheck(path, text)
            if problem:
                # One repair attempt with the error; the gates still decide.
                messages = messages + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"That file has a problem: {problem}. Reply with the "
                                                f"complete corrected contents of {path} only."},
                ]
                text = strip_fences(await complete(messages, max_tokens=budget), path)
            written[path] = text
        return written

    return implement


def model_evaluator(owner: Optional[str] = None) -> Evaluate:
    """Prompt-visible changes (skills) must not regress the instruction evals."""
    from services.memory.skill_format import parse_frontmatter
    from src.selfimprove import evals as evals_mod
    from src.selfimprove.instructions import get_store

    async def evaluate(proposal, written):
        from src.selfimprove import acceptance
        skills = {p: t for p, t in written.items() if Path(p).name == "SKILL.md"}
        prompt_checks = acceptance.parse(proposal.get("plan", "")).prompts
        if not skills:
            if prompt_checks:
                return gate("evals", False, "the plan has prompt checks but no SKILL.md was written")
            return gate("evals", True, "no prompt-visible change; skipped")
        baseline = get_store().live_text() or ""
        blocks = []
        for path, text in skills.items():
            fm, body = parse_frontmatter(text)
            blocks.append(f"## Skill: {fm.get('name') or Path(path).parent.name}\n{body[:6000]}")
        candidate = (baseline + "\n\n" + "\n\n".join(blocks)).strip()
        generate, judge = evals_mod.model_generate(owner), evals_mod.model_judge(owner)
        report = await evals_mod.run_eval(candidate, baseline, evals_mod.load_cases(), generate, judge)
        detail = {"summary": report.get("summary"), "reasons": report.get("reasons")}
        passed = bool(report.get("passed"))
        if prompt_checks:
            acc = await acceptance.run_prompt_checks(candidate, prompt_checks, generate, judge)
            failures = acceptance.judge_prompt_results(acc)
            detail["acceptance"] = failures or f"{len(prompt_checks)} acceptance check(s) passed"
            passed = passed and not failures
        return gate("evals", passed, detail)

    return evaluate


# --- one item ----------------------------------------------------------------

def _short(pid: str) -> str:
    return pid[:10]


# --- git control-file tripwire -------------------------------------------------
# Without the Docker sandbox, code run by the gates can write anywhere you can:
# into the main repo's .git (config, hooks) or your git config, where git would
# later run it. Before the gates, record the config keys that make git run a
# command, and every hook file; afterwards, any change there fails the item and
# is put back. Ordinary config edits you make meanwhile (remotes, branch
# tracking) are not commands and are left alone.

_EXEC_KEY = re.compile(
    r"^(core\.(fsmonitor|hookspath|sshcommand|pager|editor|askpass|gitproxy|attributesfile)"
    r"|filter\..+\.(clean|smudge|process)|diff\..+\.(textconv|command)|diff\.external"
    r"|merge\..+\.driver|alias\..+|credential(\..+)?\.helper|gpg(\..+)?\.program"
    r"|sequence\.editor|include\.path|includeif\..+\.path|uploadpack\..+|receivepack\..+"
    r"|remote\..+\.(uploadpack|receivepack|vcs)|url\..+\.insteadof|pager\..+"
    r"|interactive\.difffilter|(merge|diff)tool\..+\.cmd|man\..+\.cmd|browser\..+\.cmd"
    r"|web\.browser|ssh\.variant)$", re.I)


def _git_control_paths(repo: Path, wt: Path) -> Tuple[List[Path], List[Path]]:
    """(config files, hook-like dirs whose files must not change)."""
    common = Path(git(["rev-parse", "--path-format=absolute", "--git-common-dir"], repo))
    wt_dir = Path(git(["rev-parse", "--path-format=absolute", "--git-dir"], wt))
    home = Path.home()
    configs = [common / "config", wt_dir / "config.worktree", home / ".gitconfig",
               home / ".config" / "git" / "config"]
    return configs, [common / "hooks", common / "info"]


def _read_or_none(p: Path) -> Optional[bytes]:
    try:
        return p.read_bytes() if p.is_file() and not p.is_symlink() else None
    except OSError:
        return None


def exec_entries(config: Path) -> List[str]:
    """The "key=value" entries of a git config file that make git run something.
    Reads the file with `git config --list` (no includes followed, nothing run)."""
    if not config.is_file():
        return ["<symlink>"] if config.is_symlink() else []
    proc = subprocess.run(["git", "config", "--file", str(config), "--null", "--list"],
                          capture_output=True, timeout=30)
    if proc.returncode != 0:
        return ["<unreadable config>"]
    out = []
    for entry in proc.stdout.decode("utf-8", "replace").split("\0"):
        key, _, value = entry.partition("\n")
        if key and _EXEC_KEY.match(key):
            out.append(f"{key.lower()}={value}")
    return sorted(out)


def snapshot_git_control(repo: Path, wt: Path) -> Dict[str, Any]:
    configs, dirs = _git_control_paths(repo, wt)
    hooks = {}
    for d in dirs:
        if d.is_dir():
            for p in d.rglob("*"):
                if p.is_file() or p.is_symlink():
                    hooks[str(p)] = _read_or_none(p)
    return {"configs": {str(c): {"bytes": _read_or_none(c), "exec": exec_entries(c)} for c in configs},
            "hooks": hooks, "dirs": [str(d) for d in dirs]}


def restore_git_control(snap: Optional[Dict[str, Any]]) -> List[str]:
    """Undo command-running changes since ``snap``; return a description of each."""
    if not snap:
        return []
    changed = []
    for d in snap["dirs"]:
        root = Path(d)
        if root.is_dir():
            for p in list(root.rglob("*")):
                if (p.is_file() or p.is_symlink()) and str(p) not in snap["hooks"]:
                    changed.append(f"added {p}")
                    p.unlink()
    for path, original in snap["hooks"].items():
        p = Path(path)
        if _read_or_none(p) != original or (p.is_symlink() and original is not None):
            changed.append(f"changed {p}")
            if p.is_symlink() or p.exists():
                p.unlink()
            if original is not None:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(original)
    for path, before in snap["configs"].items():
        p = Path(path)
        now = exec_entries(p)
        if now == before["exec"]:
            continue
        added = sorted(set(now) - set(before["exec"])) or ["(command settings removed or changed)"]
        changed.append(f"{p}: " + "; ".join(e[:200] for e in added))
        if p.is_symlink() or (p.exists() and not p.is_dir()):
            p.unlink()
        if before["bytes"] is not None:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(before["bytes"])
    return changed


SNAPSHOT_FILE = "_git_control_snapshot.json"


def _snapshot_path(cfg: RunnerConfig) -> Path:
    return Path(cfg.worktree_root) / SNAPSHOT_FILE


def save_git_control(cfg: RunnerConfig, snap: Dict[str, Any]) -> None:
    """Keep the snapshot on disk while gates run, so a crash (or a gate that
    kills the app) still gets its git settings checked at the next start."""
    def enc(b):
        return None if b is None else base64.b64encode(b).decode("ascii")
    data = {"dirs": snap["dirs"], "hooks": {k: enc(v) for k, v in snap["hooks"].items()},
            "configs": {k: {"bytes": enc(v["bytes"]), "exec": v["exec"]}
                        for k, v in snap["configs"].items()}}
    path = _snapshot_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def load_git_control(cfg: RunnerConfig) -> Optional[Dict[str, Any]]:
    path = _snapshot_path(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    def dec(v):
        return None if v is None else base64.b64decode(v)
    return {"dirs": data["dirs"], "hooks": {k: dec(v) for k, v in data["hooks"].items()},
            "configs": {k: {"bytes": dec(v["bytes"]), "exec": v["exec"]}
                        for k, v in data["configs"].items()}}


def clear_git_control(cfg: RunnerConfig) -> None:
    try:
        _snapshot_path(cfg).unlink()
    except OSError:
        pass


def recover_after_restart(cfg: Optional[RunnerConfig] = None) -> Dict[str, Any]:
    """At startup: check git settings an interrupted item left behind, and
    remove its worktree. Returns what was found."""
    cfg = cfg or RunnerConfig.from_env()
    out: Dict[str, Any] = {"tripped": [], "worktrees": []}
    snap = load_git_control(cfg)
    if snap is not None:
        out["tripped"] = restore_git_control(snap)
        if out["tripped"]:
            _log_tripwire(None, out["tripped"])
        clear_git_control(cfg)
    root = Path(cfg.worktree_root)
    if root.is_dir():
        for wt in sorted(p for p in root.iterdir() if p.is_dir()):
            _remove_worktree(cfg, wt)
            out["worktrees"].append(wt.name)
    return out


def _restore_written(wt: Path, written: Dict[str, str]) -> List[str]:
    """Rewrite each produced file with its checked content; return those that had changed."""
    changed = []
    for path, text in (written or {}).items():
        target = wt / path
        expected = text.encode("utf-8")
        try:
            actual = target.read_bytes() if target.is_file() and not target.is_symlink() else None
        except OSError:
            actual = None
        if actual != expected:
            changed.append(path)
            if wt.resolve() not in target.parent.resolve().parents and \
                    target.parent.resolve() != wt.resolve():
                continue   # a parent was swapped for a link out of the worktree: never write through it
            if target.is_symlink() or target.is_dir():
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target, ignore_errors=True)
                else:
                    target.unlink()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(expected)
    return changed


def _log_tripwire(pid: str, tripped: List[str]) -> None:
    activity.log("queue.gate.git_safety",
                 "git-safety: FAILED. Something run by the gates changed git settings or hooks "
                 "that make git run commands; they were put back. Review this item before re-running it.",
                 ref_id=pid, detail={"changes": tripped})


def _remove_worktree(cfg: RunnerConfig, wt: Path) -> None:
    git(["worktree", "remove", "--force", str(wt)], cfg.repo, check=False)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    git(["worktree", "prune"], cfg.repo, check=False)


async def run_item(pid: str, *, implement: Implement, evaluate: Evaluate,
                   store: Optional[ProposalStore] = None,
                   cfg: Optional[RunnerConfig] = None) -> Dict[str, Any]:
    store = store or get_proposal_store()
    cfg = cfg or RunnerConfig.from_env()
    started = time.monotonic()
    gates: List[Dict[str, Any]] = []
    result: Dict[str, Any] = {"ok": False, "gates": gates}

    try:
        proposal = store.verify_approved(pid)
    except ProposalError as exc:
        activity.log("queue.item_refused", f"Not running {pid[:8]}: {exc}", ref_id=pid)
        try:
            current = store.get(pid)
            if current["status"] == "approved" and not current["held"]:
                store.mark(pid, "failed", result={"ok": False, "reason": str(exc)})
        except ProposalError:
            pass
        return {"ok": False, "reason": str(exc)}

    branch = f"selfimprove/{_short(pid)}"
    try:
        store.start(pid, approval_hash(proposal["title"], proposal["plan"], proposal["files"],
                                       proposal["kind"]), branch)
    except ProposalError as exc:
        activity.log("queue.item_refused", f"Not running {pid[:8]}: {exc}", ref_id=pid)
        return {"ok": False, "reason": str(exc)}
    activity.log("queue.item_started", f"Running: {proposal['title']}", ref_id=pid,
                 detail={"branch": branch, "files": proposal["files"]})
    wt = Path(cfg.worktree_root) / _short(pid)
    merged = False
    control: Optional[Dict[str, Any]] = None
    try:
        base = await asyncio.to_thread(ensure_target_branch, cfg)
        if wt.exists():
            await asyncio.to_thread(_remove_worktree, cfg, wt)
        if git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], cfg.repo, check=False):
            git(["branch", "-D", branch], cfg.repo)   # stale branch from an earlier failed run
        wt.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(git, ["worktree", "add", "-b", branch, str(wt), base], cfg.repo)
        result.update(branch=branch, base=base)
        control = await asyncio.to_thread(snapshot_git_control, cfg.repo, wt)
        await asyncio.to_thread(save_git_control, cfg, control)

        async def _work():
            unavailable = await asyncio.to_thread(sandbox_mod.check_available, cfg.sandbox)
            if unavailable:
                raise RunnerError(f"sandbox unavailable: {unavailable}")
            current = {f: ((wt / f).read_text(encoding="utf-8", errors="replace")
                           if (wt / f).is_file() else None) for f in proposal["files"]}
            written = await implement(proposal, current)
            for path, text in written.items():
                if path not in proposal["files"]:
                    raise RunnerError(f"implementer wrote {path}, which is not in the approved files")
                if len(text.encode("utf-8")) > cfg.max_file_bytes:
                    raise RunnerError(f"{path} is larger than {cfg.max_file_bytes} bytes")
                target = (wt / path).resolve()
                if wt.resolve() not in target.parents:
                    raise RunnerError(f"{path} escapes the worktree")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
            missing = [f for f in proposal["files"] if f not in written]
            if missing:
                raise RunnerError(f"implementer produced no content for {', '.join(missing)}")
            shrunk = check_rewrite_sizes(current, written, proposal.get("plan", ""))
            if shrunk:
                gates.append(gate("changes", False, shrunk))
                return written
            changed = changed_paths(wt)
            violations = check_change(approved_files=proposal["files"], changed=changed,
                                      contents=written, plan=proposal["plan"], root=wt)
            gates.append(gate("policy", not violations, violations or "ok"))
            activity.log("queue.gate.policy", "policy: " + ("passed" if not violations else
                         f"FAILED ({len(violations)} violation(s))"), ref_id=pid,
                         detail={"violations": violations} if violations else None)
            if violations:
                return written
            if not changed:
                gates.append(gate("changes", False, "the implementation changed nothing"))
                return written
            steps = [lambda: syntax_gate(wt, proposal["files"], cfg),
                     lambda: tests_gate(wt, proposal, cfg)]
            if proposal["kind"] == "mcp":
                steps.append(lambda: mcp_gate(wt, proposal, cfg))
            if proposal["kind"] == "core":
                steps.append(lambda: smoke_gate(wt, proposal, cfg))
            for step in steps:
                g = await asyncio.to_thread(step)
                gates.append(g)
                activity.log(f"queue.gate.{g['name']}", f"{g['name']}: {'passed' if g['ok'] else 'FAILED'}",
                             ref_id=pid)
                if not g["ok"]:
                    return written
            g = await evaluate(proposal, written)
            gates.append(g)
            activity.log("queue.gate.evals", f"evals: {'passed' if g['ok'] else 'FAILED'}", ref_id=pid)
            return written

        try:
            written = await asyncio.wait_for(_work(), timeout=cfg.item_timeout)
        except asyncio.TimeoutError:
            # The coroutine is cancelled but a gate thread and its process may
            # still be running in the worktree: end them before any cleanup.
            procs_mod.kill_all()
            await asyncio.to_thread(procs_mod.wait_idle)
            raise
        tripped = await asyncio.to_thread(restore_git_control, control)
        control = None
        clear_git_control(cfg)
        if tripped:
            gates.append(gate("git-safety", False, tripped))
            _log_tripwire(pid, tripped)
        # Gates run code (tests, the MCP server) in the worktree. Make sure the
        # files we commit are byte-for-byte what the policy gate checked: if
        # anything rewrote them, fail the item and commit the checked content.
        tampered = _restore_written(wt, written)
        if tampered:
            gates.append(gate("integrity", False,
                              [f"{f} was modified while the gates ran" for f in tampered]))
            activity.log("queue.gate.integrity", "integrity: FAILED (files changed during the gates)",
                         ref_id=pid, detail={"files": tampered})
        ok = bool(gates) and all(g["ok"] for g in gates)

        # Commit what was produced (approved files only), pass or fail, for inspection.
        safe = [f for f in proposal["files"] if f in written]
        git(["add", "--", *safe], wt)
        if git(["diff", "--cached", "--name-only"], wt):
            msg = (f"selfimprove: {proposal['title']}\n\n{'All gates passed.' if ok else 'Gates FAILED; not merged.'}"
                   f"\n\nProposal: {pid}")
            git(["-c", "user.name=Odysseus Self-Improve", "-c", "user.email=selfimprove@localhost",
                 "commit", "--no-verify", "-q", "-m", msg], wt)
            result["commit"] = git(["rev-parse", "HEAD"], wt)

        if ok and result.get("commit"):
            git(["update-ref", f"refs/heads/{cfg.target_branch}", result["commit"], base], cfg.repo)
            merged = True
        result.update(ok=ok, merged=merged)
    except asyncio.TimeoutError:
        result["reason"] = f"timed out after {cfg.item_timeout:.0f}s"
    except Exception as exc:
        result["reason"] = str(exc)[:1000]
    finally:
        result["seconds"] = round(time.monotonic() - started, 1)
        if control is not None:              # the gates were cut short: check before any more git
            tripped = await asyncio.to_thread(restore_git_control, control)
            clear_git_control(cfg)
            if tripped:
                _log_tripwire(pid, tripped)
                result["reason"] = (result.get("reason") or "") + "; git settings were tampered with"
        await asyncio.to_thread(_remove_worktree, cfg, wt)

    status = "done" if result.get("ok") and merged else "failed"
    if status == "failed":
        result["ok"] = False
        if "reason" not in result:
            bad = next((g for g in gates if not g["ok"]), None)
            result["reason"] = f"{bad['name']} gate failed" if bad else "no gates ran"
    store.mark(pid, status, result=result, branch=branch)
    if status == "done":
        activity.log("queue.item_done", f"Merged into {cfg.target_branch}: {proposal['title']}",
                     ref_id=pid, detail={"commit": result.get("commit"), "branch": branch})
    else:
        activity.log("queue.item_failed", f"Failed ({result['reason']}): {proposal['title']}",
                     ref_id=pid, detail={"branch": branch, "gates": gates})
    return result


# --- the queue ---------------------------------------------------------------

_lock = asyncio.Lock()


def runner_busy() -> bool:
    return _lock.locked()


async def run_queue(*, implement: Optional[Implement] = None, evaluate: Optional[Evaluate] = None,
                    store: Optional[ProposalStore] = None, cfg: Optional[RunnerConfig] = None,
                    max_items: Optional[int] = None, owner: Optional[str] = None,
                    wait_quiet: bool = True) -> Dict[str, Any]:
    """Run queued items until the queue is empty, paused, or ``max_items`` ran."""
    if _lock.locked():
        return {"status": "busy", "ran": []}
    async with _lock:
        store = store or get_proposal_store()
        cfg = cfg or RunnerConfig.from_env()
        implement = implement or model_implementer(owner, cfg.repo)
        evaluate = evaluate or model_evaluator(owner)
        ran: List[Dict[str, Any]] = []
        while max_items is None or len(ran) < max_items:
            if store.paused():
                break
            item = store.next_runnable()
            if not item:
                break
            if wait_quiet:
                from src.interactive_gate import wait_for_interactive_quiet
                await wait_for_interactive_quiet("selfimprove queue")
                if store.paused():
                    break
                # The wait can be long: the owner may have held, reordered,
                # edited or rejected items meanwhile, so pick again.
                item = store.next_runnable()
                if not item:
                    break
            if not ran:
                activity.log("queue.started", "Queue runner started")
            res = await run_item(item["id"], implement=implement, evaluate=evaluate, store=store, cfg=cfg)
            ran.append({"id": item["id"], "title": item["title"], "ok": res.get("ok", False),
                        "reason": res.get("reason")})
        if ran:
            ok = sum(1 for r in ran if r["ok"])
            activity.log("queue.finished", f"Queue runner finished: {ok} merged, {len(ran) - ok} failed",
                         detail={"ran": ran})
        status = "paused" if store.paused() else ("ran" if ran else "empty")
        return {"status": status, "ran": ran}
