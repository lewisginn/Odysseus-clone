"""Fork roadmap 3: acceptance checks declared in a proposal's plan."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import acceptance as A
from src.selfimprove import activity, proposals
from src.selfimprove.models import ensure_tables


def block(items):
    return "1. Do it\n\n```checks\n" + json.dumps(items) + "\n```\n"


def test_no_block_means_no_checks():
    assert not A.parse("1. Write the skill\n```python\nx = 1\n```")
    assert not A.parse("")


def test_parses_prompt_and_tool_checks():
    acc = A.parse(block([
        {"id": "p", "prompt": "Q?", "checks": [{"type": "contains", "value": "x"}]},
        {"id": "r", "prompt": "Q2?", "rubric": "mentions x"},
        {"id": "t", "tool": "parse_vcd", "arguments": {"path": "a.vcd"},
         "checks": [{"type": "regex", "value": "clk\\s+\\d"}]},
        {"id": "t2", "tool": "ping"},
    ]))
    assert [c.id for c in acc.prompts] == ["p", "r"]
    assert [(t.id, t.tool, t.arguments) for t in acc.tools] == [
        ("t", "parse_vcd", {"path": "a.vcd"}), ("t2", "ping", {})]
    assert A.parse(block({"checks": [{"id": "p", "prompt": "Q", "rubric": "r"}]})).prompts


@pytest.mark.parametrize("plan,msg", [
    ("```checks\nnot json\n```", "not valid JSON"),
    (block([]), "non-empty"),
    (block([{"prompt": "Q", "rubric": "r"}]), "needs an 'id'"),
    (block([{"id": "a", "prompt": "Q", "rubric": "r"}, {"id": "a", "prompt": "Q", "rubric": "r"}]), "duplicate"),
    (block([{"id": "a", "prompt": "Q"}]), "checks or a rubric"),
    (block([{"id": "a", "prompt": "Q", "checks": [{"type": "magic"}]}]), "unknown check type"),
    (block([{"id": "a", "tool": "bad name"}]), "bad tool name"),
    (block([{"id": "a", "tool": "t", "arguments": [1]}]), "must be an object"),
    (block([{"id": "a", "tool": "t", "checks": [{"type": "regex", "value": "("}]}]), "bad regex"),
    (block([{"id": "a", "tool": "t", "checks": [{"type": "max_chars", "value": "lots"}]}]), "needs a number"),
    (block([{"id": str(i), "prompt": "Q", "rubric": "r"} for i in range(11)]), "at most"),
    (block([{"id": "a", "prompt": "Q", "rubric": "r"}]) + block([{"id": "b", "prompt": "Q", "rubric": "r"}]), "one"),
])
def test_bad_blocks_are_rejected(plan, msg):
    with pytest.raises(A.AcceptanceError, match=msg):
        A.parse(plan)


def test_kind_rules():
    prompt = block([{"id": "p", "prompt": "Q", "rubric": "r"}])
    tool = block([{"id": "t", "tool": "x"}])
    A.validate_plan(prompt, "skill")
    A.validate_plan(tool, "mcp")
    with pytest.raises(A.AcceptanceError, match="skill proposal"):
        A.validate_plan(prompt, "core")
    with pytest.raises(A.AcceptanceError, match="mcp proposal"):
        A.validate_plan(tool, "skill")


def test_judge_results():
    tools = A.parse(block([{"id": "a", "tool": "x", "checks": [{"type": "contains", "value": "ok"}]},
                           {"id": "b", "tool": "y"}, {"id": "c", "tool": "z"}, {"id": "d", "tool": "w"}])).tools
    calls = [{"id": "a", "is_error": False, "text": "all OK"}, {"id": "b", "error": "Timeout"},
             {"id": "c", "is_error": True, "text": "bad input"}]
    assert A.judge_tool_results(tools, calls) == [
        "b: y raised Timeout", "c: z returned an error: bad input", "d: w was not called"]
    report = {"results": [
        {"id": "p", "candidate": {"error": None, "checks": [{"check": {"type": "contains", "value": "v"}, "passed": False}],
                                  "judge": None}},
        {"id": "q", "candidate": {"error": None, "checks": [], "judge": 0.3}},
        {"id": "r", "candidate": {"error": "ConnectionError: x", "checks": [], "judge": None}},
        {"id": "s", "candidate": {"error": None, "checks": [], "judge": 0.9}},
        {"id": "t", "candidate": {"error": None, "checks": [], "judge": None,
                                  "judge_error": "ValueError: judge returned no score"}},
    ]}
    assert A.judge_prompt_results(report) == [
        "p: failed contains 'v'", "q: judge score 0.30 < 0.6", "r: generation failed (ConnectionError: x)",
        "t: the judge gave no score (ValueError: judge returned no score)"]


def test_approval_rejects_bad_checks():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    ensure_tables(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    activity.set_session_factory(factory)
    try:
        store = proposals.ProposalStore(factory)
        p = store.create(title="t", plan="```checks\n[oops\n```", kind="skill",
                         files=["resources/fork_skills/dev/x/SKILL.md"])
        with pytest.raises(proposals.ProposalError, match="acceptance checks: .*JSON"):
            store.approve(p["id"])
        store.update(p["id"], plan=block([{"id": "t", "tool": "x"}]))
        with pytest.raises(proposals.ProposalError, match="mcp proposal"):
            store.approve(p["id"])
        store.update(p["id"], plan=block([{"id": "p", "prompt": "Q", "rubric": "r"}]))
        assert store.approve(p["id"])["status"] == "approved"
    finally:
        from core.database import SessionLocal
        activity.set_session_factory(SessionLocal)


def test_drafted_checks_with_runaway_regex_rejected():
    with pytest.raises(A.AcceptanceError, match="repeats a repeated group"):
        A.parse(block([{"id": "t", "tool": "x", "checks": [{"type": "regex", "value": "(a+)+$"}]}]))
    with pytest.raises(A.AcceptanceError, match="repeats a repeated group"):
        A.parse(block([{"id": "p", "prompt": "q", "checks": [{"type": "regex", "value": "(a*)*b"}]}]))
