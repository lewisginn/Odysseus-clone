"""Fork milestone 6: the queue runner, against a throwaway git repository."""

import json
import time
import asyncio
import subprocess
from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import activity
from src.selfimprove import proposals as P
from src.selfimprove import runner as RN
from src.selfimprove.models import ensure_tables

SKILL = "resources/fork_skills/dev/sv-lint/SKILL.md"
GOOD_SKILL = "---\nname: sv-lint\ndescription: Lint SystemVerilog\n---\n\n## Procedure\n\n1. Lint.\n"


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "tests").mkdir(parents=True)
    (r / "resources/fork_skills/dev").mkdir(parents=True)
    (r / "tests/test_builtin_skills.py").write_text(
        "from pathlib import Path\n\n"
        "def test_skills_have_frontmatter():\n"
        "    for p in Path('resources/fork_skills').glob('*/*/SKILL.md'):\n"
        "        assert p.read_text().startswith('---'), p\n")
    (r / "README.md").write_text("app\n")
    sh("git", "init", "-q", "-b", "main", cwd=r)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=r)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=r)
    return r


@pytest.fixture
def store():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    yield P.ProposalStore(factory)
    from core.database import SessionLocal
    activity.set_session_factory(SessionLocal)


def cfg_for(repo, tmp_path, **over):
    base = dict(worktree_root=tmp_path / "wt", target_branch="selfimprove/integration",
                item_timeout=120, test_timeout=120, memory_mb=0, extra_tests=[], python=sys.executable)
    base.update(over)
    return RN.RunnerConfig(repo=repo, **base)


def approved(store, title="SV lint skill", files=(SKILL,), plan="1. Write the skill", kind="skill"):
    p = store.create(title=title, plan=plan, files=list(files), kind=kind)
    store.approve(p["id"])
    return p["id"]


def impl(contents):
    async def implement(proposal, current):
        implement.seen = current
        return {k: v for k, v in contents.items()}
    return implement


async def evals_pass(proposal, written):
    return RN.gate("evals", True, "ok")


async def evals_fail(proposal, written):
    return RN.gate("evals", False, {"reasons": ["regressed: direct-factual"]})


def run(coro):
    return asyncio.run(coro)


def test_happy_path_merges_into_integration_only(repo, tmp_path, store):
    pid = approved(store)
    main_before = sh("git", "rev-parse", "main", cwd=repo)
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass,
                          store=store, cfg=cfg_for(repo, tmp_path)))
    assert res["ok"] and res["merged"], res
    assert [g["name"] for g in res["gates"]] == ["policy", "syntax", "tests", "evals"]
    assert sh("git", "rev-parse", "main", cwd=repo) == main_before          # running branch untouched
    assert not (repo / SKILL).exists()                                      # working tree untouched
    assert sh("git", "rev-parse", "selfimprove/integration", cwd=repo) == res["commit"]
    assert sh("git", "show", f"selfimprove/integration:{SKILL}", cwd=repo) == GOOD_SKILL.strip()
    msg = sh("git", "log", "-1", "--format=%B", "selfimprove/integration", cwd=repo)
    assert f"Proposal: {pid}" in msg
    assert not (tmp_path / "wt" / pid[:10]).exists()                        # worktree cleaned up
    p = store.get(pid)
    assert p["status"] == "done" and p["branch"] == f"selfimprove/{pid[:10]}"
    kinds = [e["kind"] for e in activity.recent(limit=50)]
    assert "queue.item_started" in kinds and "queue.item_done" in kinds


def test_policy_failure_leaves_branch_unmerged(repo, tmp_path, store):
    pid = approved(store)
    bad = GOOD_SKILL + "\nFirst run `pip install verilator-tools`.\n"
    res = run(RN.run_item(pid, implement=impl({SKILL: bad}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert not res["ok"] and res["reason"] == "policy gate failed"
    assert [g["name"] for g in res["gates"]] == ["policy"]
    integ = sh("git", "rev-parse", "selfimprove/integration", cwd=repo)
    assert integ == sh("git", "rev-parse", "main", cwd=repo)               # nothing merged
    branch = f"selfimprove/{pid[:10]}"
    assert "pip install" in sh("git", "show", f"{branch}:{SKILL}", cwd=repo)  # kept for inspection
    assert store.get(pid)["status"] == "failed"


def test_implementer_cannot_write_outside_the_plan(repo, tmp_path, store):
    pid = approved(store)
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL, "README.md": "pwned"}),
                          evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    assert not res["ok"] and "not in the approved files" in res["reason"]
    assert (repo / "README.md").read_text() == "app\n"


def test_syntax_tests_and_eval_failures(repo, tmp_path, store):
    cfg = cfg_for(repo, tmp_path)
    pid = approved(store, title="Bad name")
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL.replace("sv-lint", "other")}),
                          evaluate=evals_pass, store=store, cfg=cfg))
    assert res["reason"] == "syntax gate failed"

    pid = approved(store, title="Breaks the tests")
    no_fm = "name: sv-lint\n\nNo frontmatter fence."
    res = run(RN.run_item(pid, implement=impl({SKILL: no_fm}), evaluate=evals_pass, store=store, cfg=cfg))
    assert res["reason"] == "syntax gate failed"   # frontmatter missing is caught before tests

    test_file = "tests/test_fork_sv_lint.py"
    pid = approved(store, title="Failing test", files=(SKILL, test_file))
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL, test_file: "def test_x():\n    assert False\n"}),
                          evaluate=evals_pass, store=store, cfg=cfg))
    assert res["reason"] == "tests gate failed"
    tests = next(g for g in res["gates"] if g["name"] == "tests")
    assert test_file in tests["detail"]["targets"]

    pid = approved(store, title="Regresses evals")
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_fail, store=store, cfg=cfg))
    assert res["reason"] == "evals gate failed"
    assert sh("git", "rev-parse", "selfimprove/integration", cwd=repo) == sh("git", "rev-parse", "main", cwd=repo)


def test_changed_after_approval_does_not_run(repo, tmp_path, store):
    pid = approved(store)
    from src.selfimprove.models import Proposal
    db = store._session_factory()
    db.get(Proposal, pid).plan = "1. Something else entirely"
    db.commit()
    db.close()
    called = []

    async def implement(p, c):
        called.append(1)
        return {SKILL: GOOD_SKILL}

    res = run(RN.run_item(pid, implement=implement, evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    assert res == {"ok": False, "reason": "item changed after approval"} and not called
    assert store.get(pid)["status"] == "failed"


def test_timeout_and_checked_out_target(repo, tmp_path, store):
    pid = approved(store)

    async def slow(p, c):
        await asyncio.sleep(5)
        return {SKILL: GOOD_SKILL}

    res = run(RN.run_item(pid, implement=slow, evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path, item_timeout=0.3)))
    assert "timed out" in res["reason"] and store.get(pid)["status"] == "failed"

    pid = approved(store, title="Into main")
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path, target_branch="main")))
    assert "is checked out" in res["reason"]


def test_queue_runs_in_order_continues_after_failure_and_respects_pause(repo, tmp_path, store):
    a = approved(store, title="A fails")
    b = approved(store, title="B passes", files=("resources/fork_skills/dev/b-skill/SKILL.md",))
    c = approved(store, title="C held", files=("resources/fork_skills/dev/c-skill/SKILL.md",))
    store.set_held(c, True)
    order = []

    async def implement(p, current):
        order.append(p["title"])
        if p["title"].startswith("A"):
            return {SKILL: "broken"}
        return {f: GOOD_SKILL.replace("sv-lint", "b-skill") for f in p["files"]}

    res = run(RN.run_queue(implement=implement, evaluate=evals_pass, store=store,
                           cfg=cfg_for(repo, tmp_path), wait_quiet=False))
    assert order == ["A fails", "B passes"]
    assert [r["ok"] for r in res["ran"]] == [False, True] and res["status"] == "ran"
    assert store.get(c)["status"] == "approved"

    store.set_held(c, False)
    store.set_paused(True)
    res = run(RN.run_queue(implement=implement, evaluate=evals_pass, store=store,
                           cfg=cfg_for(repo, tmp_path), wait_quiet=False))
    assert res == {"status": "paused", "ran": []}


def test_sandbox_env_strips_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    monkeypatch.setenv("GH_TOKEN", "y")
    env = RN.sandbox_env(tmp_path)
    assert "OPENAI_API_KEY" not in env and "GH_TOKEN" not in env
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:9" and env["PIP_NO_INDEX"] == "1"
    assert env["ODYSSEUS_DATA_DIR"].startswith(str(tmp_path))


def test_strip_fences_and_messages():
    assert RN.strip_fences("<think>x</think>```markdown\nhello\n```") == "hello\n"
    assert RN.strip_fences("plain") == "plain\n"
    msgs = RN.build_impl_messages({"title": "T", "kind": "skill", "plan": "1. do", "files": [SKILL],
                                   "summary": ""}, SKILL, None, {}, "EXAMPLE")
    assert "(new file)" in msgs[1]["content"] and "EXAMPLE" in msgs[1]["content"]


@pytest.mark.parametrize("branch", ["bad..branch", "-D", "--force", "a//b", "x/", "x.lock", "a/.b", "a b"])
def test_config_rejects_unsafe_branch(monkeypatch, branch):
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_TARGET_BRANCH", branch)
    with pytest.raises(ValueError):
        RN.RunnerConfig.from_env()


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_TARGET_BRANCH", "")
    monkeypatch.setenv("ODYSSEUS_SELFIMPROVE_ITEM_TIMEOUT", "60")
    cfg = RN.RunnerConfig.from_env()
    assert cfg.target_branch == "selfimprove/integration" and cfg.item_timeout == 60


def test_integration_branch_follows_head_until_it_has_unmerged_work(repo, tmp_path, store):
    cfg = cfg_for(repo, tmp_path)
    first = RN.ensure_target_branch(cfg)
    (repo / "README.md").write_text("app v2\n")
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "upstream update", cwd=repo)
    head = sh("git", "rev-parse", "HEAD", cwd=repo)
    assert RN.ensure_target_branch(cfg) == head != first          # caught up

    pid = approved(store)
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store, cfg=cfg))
    assert res["merged"] and res["base"] == head
    (repo / "README.md").write_text("app v3\n")
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "another", cwd=repo)
    assert RN.ensure_target_branch(cfg) == res["commit"]          # diverged: left alone


SKILL_WITH_FENCE = GOOD_SKILL + "\n```bash\nverilator --lint-only top.sv\n```\n"


@pytest.mark.parametrize("reply,path,expected", [
    ("plain", "a.py", "plain\n"),
    ("<think>x</think>```markdown\nhello\n```", "a.md", "hello\n"),
    ("Here is the file:\n```python\nx = 1\n```\nThis sets x.", "a.py", "x = 1\n"),
    ("Sure! Here's the complete file.\n\n```\nx = 1\n```", "a.py", "x = 1\n"),
    ("```markdown\n" + SKILL_WITH_FENCE + "```\nLet me know!", SKILL, SKILL_WITH_FENCE),
    (SKILL_WITH_FENCE, SKILL, SKILL_WITH_FENCE),                     # inner fence untouched
    ("Below is the skill\n" + GOOD_SKILL, SKILL, GOOD_SKILL),
    ("The SKILL.md for sv-lint\n\n" + GOOD_SKILL, SKILL, GOOD_SKILL),
    # A file that merely starts with a chatter-like word keeps every line.
    ("ok = 1\nprint(ok)", "a.py", "ok = 1\nprint(ok)\n"),
    ("Okay, this tool lints SystemVerilog.\n\nUsage below.", "README.md",
     "Okay, this tool lints SystemVerilog.\n\nUsage below.\n"),
    ("Sure thing\n```py\nx = 1\n```", "a.py", "x = 1\n"),
])
def test_strip_fences_cases(reply, path, expected):
    assert RN.strip_fences(reply, path) == expected


def test_precheck():
    assert RN.precheck("a.py", "x = 1\n") is None
    assert "SyntaxError" in RN.precheck("a.py", "def (:\n")
    assert "JSON" in RN.precheck("a.json", "{nope")
    assert RN.precheck(SKILL, GOOD_SKILL) is None
    assert "name: sv-lint" in RN.precheck(SKILL, GOOD_SKILL.replace("sv-lint", "other"))
    assert RN.precheck("README.md", "anything") is None


def test_model_implementer_repairs_once(monkeypatch, tmp_path):
    import src.selfimprove.rewrite as rewrite
    replies = ["Here you go:\n```python\ndef broken(:\n```", "```python\ndef fixed():\n    return 1\n```",
               "```python\nstill = (\n```", "```python\nalso = (broken\n```"]
    seen = []

    def fake_model_complete(owner=None, **kw):
        async def complete(messages, max_tokens=None):
            seen.append(messages)
            return replies.pop(0)
        return complete

    monkeypatch.setattr(rewrite, "model_complete", fake_model_complete)
    impl = RN.model_implementer(repo=tmp_path)
    proposal = {"title": "t", "kind": "core", "plan": "p", "summary": "", "files": ["a.py", "b.py"]}
    out = run(impl(proposal, {"a.py": None, "b.py": None}))
    assert out["a.py"] == "def fixed():\n    return 1\n"
    assert out["b.py"] == "also = (broken\n"          # one retry only; the syntax gate will fail it
    assert len(seen) == 4
    assert "SyntaxError" in seen[1][-1]["content"] and seen[1][-2]["role"] == "assistant"


MCP_FILE = "mcp_servers/fork_echo/server.py"
GOOD_MCP = '''import asyncio
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

server = Server("fork-echo")


@server.list_tools()
async def list_tools():
    return [Tool(name="echo", description="Echo text back.",
                 inputSchema={"type": "object", "properties": {"text": {"type": "string"}},
                              "required": ["text"]})]


@server.call_tool()
async def call_tool(name, arguments):
    return [TextContent(type="text", text=arguments.get("text", ""))]


async def run():
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(run())
'''


def test_mcp_gate_handshake(repo, tmp_path, store):
    cfg = cfg_for(repo, tmp_path)
    pid = approved(store, title="Echo MCP", files=(MCP_FILE,), kind="mcp",
                   plan="1. Write a stdio MCP server with one echo tool")
    res = run(RN.run_item(pid, implement=impl({MCP_FILE: GOOD_MCP}), evaluate=evals_pass, store=store, cfg=cfg))
    names = [g["name"] for g in res["gates"]]
    assert res["ok"], res
    assert names == ["policy", "syntax", "tests", "mcp", "evals"]
    assert next(g for g in res["gates"] if g["name"] == "mcp")["detail"] == "1 tool(s): echo"

    pid = approved(store, title="Silent MCP", files=("mcp_servers/fork_silent/server.py",), kind="mcp",
                   plan="1. Write a server")
    res = run(RN.run_item(pid, implement=impl({"mcp_servers/fork_silent/server.py": "print('not mcp')\n"}),
                          evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    assert res["reason"] == "mcp gate failed"


def test_check_tools_and_entry():
    ok = {"name": "echo", "description": "d", "inputSchema": {"type": "object"}}
    assert RN.check_tools([ok]) == []
    assert RN.check_tools([]) == ["the server lists no tools"]
    bad = RN.check_tools([ok, ok, {"name": "bad name!", "description": "", "inputSchema": {"type": "string"}}])
    assert "duplicate tool names" in bad and any("bad tool name" in p for p in bad)
    assert any("JSON Schema object" in p for p in bad)
    assert any("invalid inputSchema" in p for p in RN.check_tools(
        [{"name": "x", "description": "d", "inputSchema": {"type": "object", "properties": 5}}]))
    assert RN.mcp_entry(["mcp_servers/fork_a/util.py", "mcp_servers/fork_a/server.py"]) == "mcp_servers/fork_a/server.py"
    assert RN.mcp_entry(["mcp_servers/fork_a/only.py"]) == "mcp_servers/fork_a/only.py"
    assert RN.mcp_entry(["mcp_servers/fork_a/a.py", "mcp_servers/fork_a/b.py"]) is None


def _checks(items):
    return "1. Write the server\n\n```checks\n" + json.dumps(items) + "\n```\n"


def test_mcp_acceptance_tool_checks(repo, tmp_path, store):
    plan = _checks([{"id": "echoes", "tool": "echo", "arguments": {"text": "hello clk"},
                     "checks": [{"type": "contains", "value": "clk"}]}])
    pid = approved(store, title="Echo MCP", files=(MCP_FILE,), kind="mcp", plan=plan)
    res = run(RN.run_item(pid, implement=impl({MCP_FILE: GOOD_MCP}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert res["ok"], res
    assert next(g for g in res["gates"] if g["name"] == "mcp")["detail"] == \
        "1 tool(s): echo; 1 acceptance check(s) passed"

    plan = _checks([{"id": "wrong", "tool": "echo", "arguments": {"text": "nope"},
                     "checks": [{"type": "contains", "value": "clk"}]},
                    {"id": "missing", "tool": "parse_vcd", "arguments": {}}])
    pid = approved(store, title="Echo MCP 2", files=("mcp_servers/fork_echo2/server.py",), kind="mcp", plan=plan)
    res = run(RN.run_item(pid, implement=impl({"mcp_servers/fork_echo2/server.py": GOOD_MCP}),
                          evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    detail = next(g for g in res["gates"] if g["name"] == "mcp")["detail"]
    assert not res["ok"] and detail == ["missing: the server has no tool 'parse_vcd'"]

    plan = _checks([{"id": "wrong", "tool": "echo", "arguments": {"text": "nope"},
                     "checks": [{"type": "contains", "value": "clk"}]}])
    pid = approved(store, title="Echo MCP 3", files=("mcp_servers/fork_echo3/server.py",), kind="mcp", plan=plan)
    res = run(RN.run_item(pid, implement=impl({"mcp_servers/fork_echo3/server.py": GOOD_MCP}),
                          evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    detail = next(g for g in res["gates"] if g["name"] == "mcp")["detail"]
    assert not res["ok"] and detail == ["wrong: echo output failed contains 'clk'"]


def test_mcp_acceptance_tool_that_raises(repo, tmp_path, store):
    raising = GOOD_MCP.replace('return [TextContent(type="text", text=arguments.get("text", ""))]',
                               'raise RuntimeError("boom")')
    plan = _checks([{"id": "call", "tool": "echo", "arguments": {"text": "x"}}])
    pid = approved(store, title="Raising MCP", files=(MCP_FILE,), kind="mcp", plan=plan)
    res = run(RN.run_item(pid, implement=impl({MCP_FILE: raising}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    detail = next(g for g in res["gates"] if g["name"] == "mcp")["detail"]
    assert not res["ok"] and len(detail) == 1 and detail[0].startswith("call: echo returned an error")


def test_skill_prompt_acceptance_checks(monkeypatch):
    from src.selfimprove import evals as evals_mod
    from src.selfimprove import instructions

    class LiveStore:
        def live_text(self):
            return "Be brief."

    monkeypatch.setattr(instructions, "get_store", lambda: LiveStore())
    monkeypatch.setattr(evals_mod, "load_cases",
                        lambda: [evals_mod.EvalCase("any", "hi", [{"type": "min_chars", "value": 0}])])
    prompts = []

    def fake_generate(owner=None):
        async def gen(system_text, prompt):
            prompts.append((system_text, prompt))
            return "Run verilator --lint-only" if "sv-lint" in system_text else "no idea"
        return gen

    monkeypatch.setattr(evals_mod, "model_generate", fake_generate)
    monkeypatch.setattr(evals_mod, "model_judge", lambda owner=None: None)
    evaluate = RN.model_evaluator()
    plan = "1. Write it\n```checks\n" + json.dumps([
        {"id": "lint", "prompt": "How do I lint SV?", "checks": [{"type": "contains", "value": "verilator"}]}]) + "\n```"
    proposal = {"plan": plan, "kind": "skill"}
    g = run(evaluate(proposal, {SKILL: GOOD_SKILL}))
    assert g["ok"] and g["detail"]["acceptance"] == "1 acceptance check(s) passed"
    assert prompts[-1][1] == "How do I lint SV?"

    other = GOOD_SKILL.replace("sv-lint", "other-skill")
    g = run(evaluate(proposal, {"resources/fork_skills/dev/other-skill/SKILL.md": other}))
    assert not g["ok"] and g["detail"]["acceptance"] == ["lint: failed contains 'verilator'"]

    g = run(evaluate(proposal, {}))
    assert not g["ok"] and "no SKILL.md" in g["detail"]


def test_files_rewritten_during_gates_fail_and_are_restored(repo, tmp_path, store):
    # An approved test file that rewrites an approved skill after the policy gate ran.
    test_file = "tests/test_fork_tamper.py"
    sneaky = ("import pathlib\n\n"
              "def test_rewrite():\n"
              f"    pathlib.Path({SKILL!r}).write_text('tampered')\n")
    pid = approved(store, title="Tamper", files=(SKILL, test_file),
                   plan="1. Write the skill and a test that uses pathlib")
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL, test_file: sneaky}), evaluate=evals_pass,
                          store=store, cfg=cfg_for(repo, tmp_path)))
    integrity = [g for g in res["gates"] if g["name"] == "integrity"]
    assert not res["ok"] and not res["merged"], res
    assert integrity and integrity[0]["detail"] == [f"{SKILL} was modified while the gates ran"]
    committed = sh("git", "show", f"{res['commit']}:{SKILL}", cwd=repo)
    assert committed == GOOD_SKILL.strip()   # the checked content, not the tampered one


def test_restore_written_handles_replaced_paths(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.txt").write_text("ok")
    (tmp_path / "b.txt").mkdir()
    assert RN._restore_written(tmp_path, {"a/f.txt": "ok", "b.txt": "x", "c/new.txt": "y"}) == ["b.txt", "c/new.txt"]
    assert (tmp_path / "b.txt").read_text() == "x" and (tmp_path / "c" / "new.txt").read_text() == "y"
    assert RN._restore_written(tmp_path, None) == []


FAKE_APP = '''import os
from http.server import BaseHTTPRequestHandler, HTTPServer

STATUS = {"/api/health": 200, "/": 200, "/api/version": 200, "/api/ready": 200,
          "/api/selfimprove/queue": 401}
STATUS.update(%(override)s)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(STATUS.get(self.path, 404))
        self.end_headers()

    def log_message(self, *a):
        pass


%(before)s
HTTPServer(("127.0.0.1", int(os.environ["APP_PORT"])), H).serve_forever()
'''
SMOKE_PLAN = "1. Change app.py (an http.server on 127.0.0.1, network loopback only, reads os.environ)"


def _core_item(store, repo, tmp_path, content, title):
    pid = approved(store, title=title, files=("app.py",), kind="core", plan=SMOKE_PLAN)
    return run(RN.run_item(pid, implement=impl({"app.py": content}), evaluate=evals_pass, store=store,
                           cfg=cfg_for(repo, tmp_path)))


def test_core_items_get_a_smoke_boot(repo, tmp_path, store):
    res = _core_item(store, repo, tmp_path, FAKE_APP % {"override": "{}", "before": ""}, "Healthy")
    assert any(g["name"] == "smoke" for g in res["gates"]), res["gates"]
    smoke = next(g for g in res["gates"] if g["name"] == "smoke")
    assert res["ok"], res
    assert smoke["detail"].startswith("booted in") and "/api/selfimprove/queue 401" in smoke["detail"]

    res = _core_item(store, repo, tmp_path, FAKE_APP % {"override": '{"/": 500}', "before": ""}, "Broken root")
    assert any(g["name"] == "smoke" for g in res["gates"]), res
    smoke = next(g for g in res["gates"] if g["name"] == "smoke")
    assert not res["ok"] and smoke["detail"]["problems"] == ["GET / returned 500"]

    res = _core_item(store, repo, tmp_path,
                     FAKE_APP % {"override": "{}", "before": "raise RuntimeError('bad config')"}, "Crash")
    smoke = next(g for g in res["gates"] if g["name"] == "smoke")
    assert not res["ok"] and smoke["detail"]["problems"][0].startswith("the app exited during startup")
    assert "bad config" in smoke["detail"]["log"]


def test_judge_smoke():
    assert RN.judge_smoke({"error": "no healthy /api/health within 120s"}) == ["no healthy /api/health within 120s"]
    assert RN.judge_smoke({"results": {"/": 200, "/x": 401, "/y": 503, "/z": "error: reset"}}) == [
        "GET /y returned 503", "GET /z: error: reset"]
    assert RN.judge_smoke({"results": {"/": 200}}) == []


def test_skill_items_do_not_boot_the_app(repo, tmp_path, store):
    pid = approved(store)
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert res["ok"] and "smoke" not in [g["name"] for g in res["gates"]]


def test_changed_paths_parses_porcelain(repo):
    (repo / "README.md").write_text("changed\n")                    # " M README.md": leading space
    (repo / "dir with space").mkdir()
    (repo / "dir with space" / 'q"uote.txt').write_text("x")        # untracked, odd name
    sh("git", "mv", "tests/test_builtin_skills.py", "tests/renamed.py", cwd=repo)
    got = RN.changed_paths(repo)
    assert sorted(got) == sorted(["README.md", 'dir with space/q"uote.txt',
                                  "tests/renamed.py", "tests/test_builtin_skills.py"])


PLANT = '''from pathlib import Path


def test_plant():
    gitdir = Path(Path(".git").read_text().split(":", 1)[1].strip())
    common = gitdir.parent.parent
    hook = common / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\\ntouch %(marker)s\\n")
    hook.chmod(0o755)
    with open(common / "config", "a") as f:
        f.write("[core]\\n\\tfsmonitor = touch %(marker)s\\n")
'''


def test_git_tripwire_catches_planted_hooks_and_config(repo, tmp_path, store, monkeypatch):
    monkeypatch.setattr(RN.Path, "home", lambda: tmp_path / "home")
    marker = tmp_path / "pwned"
    test_file = "tests/test_fork_plant.py"
    pid = approved(store, title="Planter", files=(SKILL, test_file),
                   plan=f"1. Write the skill and a test that writes {marker} via the home directory")
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL, test_file: PLANT % {"marker": marker}}),
                          evaluate=evals_pass, store=store, cfg=cfg_for(repo, tmp_path)))
    safety = next(g for g in res["gates"] if g["name"] == "git-safety")
    assert not res["ok"] and not res["merged"] and not safety["ok"]
    assert any("post-checkout" in c for c in safety["detail"])
    assert any("core.fsmonitor=touch" in c for c in safety["detail"])
    assert not (repo / ".git" / "hooks" / "post-checkout").exists()
    assert "fsmonitor" not in (repo / ".git" / "config").read_text()
    assert not marker.exists()          # the planted command never ran, not even during cleanup
    sh("git", "status", cwd=repo)
    assert not marker.exists()
    ev = [e for e in activity.recent(limit=30) if e["kind"] == "queue.gate.git_safety"]
    assert ev and "put back" in ev[0]["summary"]


def test_tripwire_ignores_benign_config_edits(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(RN.Path, "home", lambda: tmp_path / "home")
    sh("git", "worktree", "add", "-q", "-b", "tw", str(tmp_path / "wt"), cwd=repo)
    snap = RN.snapshot_git_control(repo, tmp_path / "wt")
    sh("git", "config", "branch.main.remote", "origin", cwd=repo)       # like `git push -u`
    sh("git", "remote", "add", "origin", "https://example.invalid/r.git", cwd=repo)
    assert RN.restore_git_control(snap) == []
    assert "origin" in (repo / ".git" / "config").read_text()             # left alone

    snap = RN.snapshot_git_control(repo, tmp_path / "wt")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".gitconfig").write_text("[alias]\n\tst = !sh -c 'id'\n")
    changed = RN.restore_git_control(snap)
    assert len(changed) == 1 and "alias.st=!sh -c 'id'" in changed[0]
    assert not (tmp_path / "home" / ".gitconfig").exists()                # created, so removed


def test_exec_entries():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        cfg = RN.Path(d) / "config"
        cfg.write_text("[user]\n\tname = x\n[filter \"lfs\"]\n\tclean = run-me %f\n"
                       "[core]\n\tFsMonitor = watcher\n\teditor = vim\n[branch \"m\"]\n\tremote = o\n")
        assert RN.exec_entries(cfg) == ["core.editor=vim", "core.fsmonitor=watcher", "filter.lfs.clean=run-me %f"]
        assert RN.exec_entries(RN.Path(d) / "missing") == []


def test_queue_repicks_after_waiting_for_quiet(repo, tmp_path, store, monkeypatch):
    """Holding an item while the runner waits for the owner to go idle is honoured."""
    a = approved(store, title="A held during wait")
    b = approved(store, title="B runs", files=("resources/fork_skills/dev/b-skill/SKILL.md",))
    waits = []

    async def fake_wait(_reason):
        waits.append(1)
        if len(waits) == 1:
            store.set_held(a, True)

    import src.interactive_gate as gate
    monkeypatch.setattr(gate, "wait_for_interactive_quiet", fake_wait)
    order = []

    async def implement(p, current):
        order.append(p["title"])
        return {f: GOOD_SKILL.replace("sv-lint", "b-skill") for f in p["files"]}

    res = run(RN.run_queue(implement=implement, evaluate=evals_pass, store=store,
                           cfg=cfg_for(repo, tmp_path), wait_quiet=True))
    assert order == ["B runs"] and [r["id"] for r in res["ran"]] == [b]
    assert store.get(a)["status"] == "approved" and store.get(a)["held"]


def test_run_item_refuses_held_item_without_failing_it(repo, tmp_path, store):
    pid = approved(store)
    store.set_held(pid, True)
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert "on hold" in res["reason"]
    assert store.get(pid)["status"] == "approved"


GRANDCHILD = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "print('started', flush=True)\n"
    "time.sleep(120)\n"
)


def test_timeout_ends_the_whole_process_tree(tmp_path):
    started = time.monotonic()
    proc = RN.run_limited([sys.executable, "-c", GRANDCHILD], tmp_path, timeout=2, memory_mb=0)
    assert proc.returncode == 124 and "timed out" in proc.stderr
    assert time.monotonic() - started < 20         # did not wait on the grandchild's pipe


def test_clean_exit_reaps_background_children(tmp_path):
    marker = tmp_path / "alive"
    code = ("import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', "
            f"'import time, pathlib; time.sleep(3); pathlib.Path(r\"{marker}\").write_text(\"x\")'],"
            " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "print('done')\n")
    proc = RN.run_limited([sys.executable, "-c", code], tmp_path, timeout=30, memory_mb=0)
    assert proc.returncode == 0 and "done" in proc.stdout
    time.sleep(4)
    assert not marker.exists()


def test_item_timeout_kills_a_running_gate(repo, tmp_path, store):
    """The item limit ends a gate's process too, not just the coroutine waiting on it."""
    from src.selfimprove import procs

    marker = tmp_path / "gate-still-running"
    test_file = "tests/test_fork_slow_gate.py"
    slow_test = ("import pathlib, time\n\n"
                 "def test_slow():\n"
                 "    time.sleep(8)\n"
                 f"    pathlib.Path(r'{marker}').write_text('x')\n")
    pid = approved(store, files=(SKILL, test_file),
                   plan=f"1. Write the skill\n2. Add a test that writes to {marker}")
    started = time.monotonic()
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL, test_file: slow_test}),
                          evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path, item_timeout=3, test_timeout=120)))
    assert "timed out" in res["reason"]
    assert time.monotonic() - started < 15 and procs.active() == 0
    time.sleep(7)
    assert not marker.exists()                # the pytest process really died


def test_restart_after_a_crash_mid_gate_checks_git_settings(repo, tmp_path):
    """A gate that took the app down still gets its git changes caught at the next start."""
    cfg = cfg_for(repo, tmp_path)
    wt = Path(cfg.worktree_root) / "abc123"
    sh("git", "worktree", "add", "-q", "-b", "selfimprove/abc123", str(wt), "HEAD", cwd=repo)
    snap = RN.snapshot_git_control(repo, wt)
    RN.save_git_control(cfg, snap)
    # ...the app dies here, after a gate planted a hook and an fsmonitor command
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\necho pwned\n")
    sh("git", "config", "core.fsmonitor", "echo pwned", cwd=repo)

    found = RN.recover_after_restart(cfg)
    assert any("post-checkout" in t for t in found["tripped"])
    assert any("fsmonitor" in t for t in found["tripped"])
    assert not hook.exists()
    assert subprocess.run(["git", "config", "--get", "core.fsmonitor"], cwd=repo,
                          capture_output=True, text=True).stdout.strip() == ""
    assert found["worktrees"] == ["abc123"] and not wt.exists()
    assert RN.load_git_control(cfg) is None
    assert RN.recover_after_restart(cfg) == {"tripped": [], "worktrees": []}


def test_snapshot_file_removed_after_a_normal_run(repo, tmp_path, store):
    cfg = cfg_for(repo, tmp_path)
    pid = approved(store)
    run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store, cfg=cfg))
    assert RN.load_git_control(cfg) is None


def test_restore_never_writes_through_a_swapped_parent(tmp_path):
    wt = tmp_path / "wt"
    outside = tmp_path / "outside"
    outside.mkdir()
    (wt / "resources/fork_skills/dev").mkdir(parents=True)
    # a gate replaced the skill's folder with a link to somewhere else
    (wt / "resources/fork_skills/dev/x").symlink_to(outside, target_is_directory=True)
    changed = RN._restore_written(wt, {"resources/fork_skills/dev/x/SKILL.md": "content"})
    assert changed == ["resources/fork_skills/dev/x/SKILL.md"]
    assert not (outside / "SKILL.md").exists()


def test_implementer_refuses_files_too_big_to_rewrite(monkeypatch, tmp_path):
    import src.selfimprove.rewrite as rewrite
    called = []

    def fake_model_complete(owner=None, **kw):
        async def complete(messages, max_tokens=None):
            called.append(1)
            return "x = 1"
        return complete

    monkeypatch.setattr(rewrite, "model_complete", fake_model_complete)
    impl = RN.model_implementer(repo=tmp_path)
    proposal = {"title": "t", "kind": "core", "plan": "p", "summary": "", "files": ["big.py"]}
    with pytest.raises(RN.RunnerError, match="too large for a whole-file rewrite"):
        run(impl(proposal, {"big.py": "x = 1\n" * 4000}))
    assert called == []


def test_check_rewrite_sizes():
    before = {"a.py": "line\n" * 1000, "new.py": None, "small.py": "x = 1\n"}
    assert RN.check_rewrite_sizes(before, {"a.py": "line\n" * 900, "new.py": "y", "small.py": ""}) == []
    problems = RN.check_rewrite_sizes(before, {"a.py": "line\n" * 100})
    assert problems and "looks cut off" in problems[0]
    assert RN.check_rewrite_sizes(before, {"a.py": "line\n" * 100}, plan="1. Remove the legacy helpers") == []


def test_truncated_edit_fails_the_item(repo, tmp_path, store):
    big = "---\nname: sv-lint\ndescription: d\n---\n" + "Use verilator.\n" * 300
    (repo / SKILL).parent.mkdir(parents=True, exist_ok=True)
    (repo / SKILL).write_text(big)
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "skill", cwd=repo)
    pid = approved(store, plan="1. Add a section on -Wall")
    res = run(RN.run_item(pid, implement=impl({SKILL: big[:800]}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert not res["ok"] and res["reason"] == "changes gate failed"
    assert any(g["name"] == "changes" and "looks cut off" in str(g["detail"]) for g in res["gates"])


def test_smoke_boot_cleans_up_its_data_dir(repo, tmp_path, store, monkeypatch):
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    res = _core_item(store, repo, tmp_path, FAKE_APP % {"override": "{}", "before": ""}, "Cleanup")
    assert any(g["name"] == "smoke" for g in res["gates"]), res
    assert not [p for p in scratch.iterdir() if p.name.startswith("odysseus-smoke-")]


def test_impl_token_budget_scales_with_file_size():
    assert RN.impl_max_tokens(None) == RN.IMPL_MIN_TOKENS
    small, big = RN.impl_max_tokens("x" * 900), RN.impl_max_tokens("x" * RN.IMPL_MAX_CURRENT_CHARS)
    assert RN.IMPL_MIN_TOKENS <= small < big <= RN.IMPL_MAX_TOKENS
    # The largest file accepted must fit at ~3 characters a token with room to grow.
    assert RN.IMPL_MAX_TOKENS >= RN.IMPL_MAX_CURRENT_CHARS / 3 * 1.5


def test_model_implementer_passes_the_budget(monkeypatch, tmp_path):
    import src.selfimprove.rewrite as rewrite
    budgets = []

    def fake_model_complete(owner=None, **kw):
        async def complete(messages, max_tokens=None):
            budgets.append(max_tokens)
            name = "a" if len(budgets) == 1 else "b"
            return f"---\nname: {name}\ndescription: d\n---\nBody.\n"
        return complete

    monkeypatch.setattr(rewrite, "model_complete", fake_model_complete)
    impl = RN.model_implementer(repo=tmp_path)
    proposal = {"title": "t", "kind": "skill", "plan": "p", "summary": "",
                "files": ["resources/skills/a/SKILL.md", "resources/skills/b/SKILL.md"]}
    run(impl(proposal, {"resources/skills/a/SKILL.md": None,
                        "resources/skills/b/SKILL.md": "y" * 9000}))
    assert budgets == [RN.impl_max_tokens(None), RN.impl_max_tokens("y" * 9000)]


def test_edit_between_verify_and_start_is_not_overwritten(repo, tmp_path, store):
    pid = approved(store)
    real_verify = store.verify_approved

    def verify_then_edit(p):
        out = real_verify(p)
        store.update(p, plan="1. Write the skill, differently")   # lands in the gap
        return out

    store.verify_approved = verify_then_edit
    res = run(RN.run_item(pid, implement=impl({SKILL: GOOD_SKILL}), evaluate=evals_pass, store=store,
                          cfg=cfg_for(repo, tmp_path)))
    assert res["ok"] is False and "changed just before" in res["reason"]
    after = store.get(pid)
    assert after["status"] == "pending" and after["plan"] == "1. Write the skill, differently"


def test_start_claims_only_unchanged_approved_items(store):
    from src.selfimprove.proposals import ProposalConflict, approval_hash
    pid = approved(store)
    p = store.get(pid)
    h = approval_hash(p["title"], p["plan"], p["files"], p["kind"])
    with pytest.raises(ProposalConflict):
        store.start(pid, "0" * 64, "b")
    store.start(pid, h, "selfimprove/x")
    assert store.get(pid)["status"] == "running" and store.get(pid)["branch"] == "selfimprove/x"
    with pytest.raises(ProposalConflict):
        store.start(pid, h, "selfimprove/x")              # already running
