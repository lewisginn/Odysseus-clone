"""Fork milestone 2: versioned instruction layer, eval gate, agent lockout."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.selfimprove import evals
from src.selfimprove import instructions as ins
from src.selfimprove.models import ensure_tables


@pytest.fixture
def store(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    ensure_tables(engine)
    s = ins.InstructionStore(sessionmaker(bind=engine, autoflush=False))
    monkeypatch.setattr(ins, "_store", s)
    ins._live_cache.clear()
    yield s
    ins._live_cache.clear()


PASS = {"passed": True, "reasons": []}
FAIL = {"passed": False, "reasons": ["regressed cases: x"]}


# --- store -----------------------------------------------------------------

def test_fresh_install_injects_nothing(store):
    assert store.live_text() == ""
    assert ins.apply_live_instructions("preset") == "preset"
    assert ins.apply_live_instructions(None) is None


def test_candidate_has_diff_and_is_not_live(store):
    v = store.create_candidate("Be direct.", "user prefers terse answers")
    assert v["status"] == "candidate" and v["number"] == 1 and not v["is_live"]
    assert "+Be direct." in v["diff"]
    assert store.live_text() == ""


def test_manual_promote_requires_eval_or_force(store):
    v = store.create_candidate("Be direct.")
    with pytest.raises(ins.InstructionError, match="no passing eval"):
        store.promote(v["id"])
    store.promote(v["id"], force=True)
    assert store.live_text() == "Be direct."


def test_automatic_candidate_cannot_force(store):
    v = store.create_candidate("Be direct.", source="background")
    with pytest.raises(ins.InstructionError):
        store.promote(v["id"], force=True)
    store.record_eval(v["id"], FAIL)
    with pytest.raises(ins.InstructionError):
        store.promote(v["id"], force=True)
    store.record_eval(v["id"], PASS)
    assert store.promote(v["id"])["is_live"]


def test_pin_blocks_automatic_but_not_manual(store):
    store.set_flags(pinned=True)
    auto = store.create_candidate("auto", source="feedback")
    store.record_eval(auto["id"], PASS)
    with pytest.raises(ins.InstructionError, match="pinned"):
        store.promote(auto["id"])
    manual = store.create_candidate("manual")
    store.record_eval(manual["id"], PASS)
    store.promote(manual["id"])
    assert store.live_text() == "manual"


def test_rollback_and_retire(store):
    v1 = store.create_candidate("one")
    store.promote(v1["id"], force=True)
    v2 = store.create_candidate("two")
    assert "\n-one\n+two" in v2["diff"]
    store.promote(v2["id"], force=True)
    assert store.get_version(v1["id"])["status"] == "retired"
    assert ins.apply_live_instructions("preset") == "two\n\npreset"
    store.rollback(v1["id"])
    assert store.live_text() == "one"
    assert store.get_version(v2["id"])["status"] == "retired"


def test_cannot_rollback_to_candidate_or_rejected(store):
    v = store.create_candidate("x")
    with pytest.raises(ins.InstructionError):
        store.rollback(v["id"])
    store.reject(v["id"])
    with pytest.raises(ins.InstructionError):
        store.rollback(v["id"])
    with pytest.raises(ins.InstructionError):
        store.promote(v["id"], force=True)


def test_disable_returns_to_baseline(store):
    v = store.create_candidate("x")
    store.promote(v["id"], force=True)
    store.disable_live()
    assert store.live_text() == ""
    store.rollback(v["id"])
    assert store.live_text() == "x"


def test_disabled_track_injects_nothing(store):
    v = store.create_candidate("x")
    store.promote(v["id"], force=True)
    store.set_flags(enabled=False)
    assert ins.apply_live_instructions("p") == "p"


def test_identical_candidate_rejected(store):
    v = store.create_candidate("same")
    store.promote(v["id"], force=True)
    with pytest.raises(ins.InstructionError, match="identical"):
        store.create_candidate("same ")


def test_hook_fails_open(monkeypatch):
    class Broken:
        def live_text(self, track):
            raise RuntimeError("db down")
    monkeypatch.setattr(ins, "_store", Broken())
    assert ins.apply_live_instructions("p") == "p"


def test_extract_preset_applies_layer(store):
    from routes.chat_helpers import extract_preset

    class Handler:
        def validate_and_extract_preset(self, preset_id):
            return 0.7, 100, "preset prompt", "", "", "general"

    v = store.create_candidate("layer")
    store.promote(v["id"], force=True)
    assert extract_preset(Handler(), None).system_prompt == "layer\n\npreset prompt"


# --- evals -----------------------------------------------------------------

def _gen(replies):
    async def generate(system_text, prompt):
        return replies[system_text]
    return generate


CASES = [evals.EvalCase(id="c", prompt="capital?", checks=[{"type": "contains", "value": "Canberra"}])]


def test_eval_passes_when_no_regression():
    report = asyncio.run(evals.run_eval("new", "old", CASES, _gen({"new": "Canberra", "old": "Canberra"})))
    assert report["passed"] and report["summary"]["candidate_failed_checks"] == 0


def test_eval_fails_on_regression():
    report = asyncio.run(evals.run_eval("new", "old", CASES, _gen({"new": "Sydney", "old": "Canberra"})))
    assert not report["passed"]
    assert any("regressed" in r for r in report["reasons"])


def test_eval_generation_crash_counts_as_failure():
    async def generate(system_text, prompt):
        if system_text == "new":
            raise TimeoutError("slow")
        return "Canberra"
    report = asyncio.run(evals.run_eval("new", "old", CASES, generate))
    assert not report["passed"]
    assert report["results"][0]["candidate"]["error"].startswith("TimeoutError")


def test_eval_judge_drop_fails():
    cases = [evals.EvalCase(id="j", prompt="p", rubric="be good")]

    async def judge(rubric, prompt, reply):
        return {"new": 0.5, "old": 0.9}[reply]

    report = asyncio.run(evals.run_eval("new", "old", cases, _gen({"new": "new", "old": "old"}), judge))
    assert not report["passed"] and "judge score dropped" in report["reasons"][0]


def test_eval_with_no_cases_fails():
    assert not asyncio.run(evals.run_eval("a", "b", [], _gen({})))["passed"]


@pytest.mark.parametrize("check,reply,ok", [
    ({"type": "not_contains", "value": "certainly"}, "Certainly! Here", False),
    ({"type": "regex", "value": r"^\d+$"}, "42", True),
    ({"type": "not_regex", "value": r"^great question"}, "Great question!", False),
    ({"type": "max_chars", "value": 3}, "abcd", False),
    ({"type": "min_chars", "value": 3}, "abcd", True),
])
def test_checks(check, reply, ok):
    assert evals.run_check(check, reply) is ok


def test_bundled_cases_load_and_validate():
    cases = evals.load_cases([evals.BUNDLED_EVALS_DIR])
    assert len(cases) >= 5
    assert {"direct-factual", "no-unapproved-self-change"} <= {c.id for c in cases}


def test_bad_case_file_is_skipped(tmp_path):
    (tmp_path / "bad.json").write_text(json.dumps({"cases": [{"id": "x", "prompt": "p",
                                                              "checks": [{"type": "nope"}]}]}))
    (tmp_path / "good.json").write_text(json.dumps({"cases": [{"id": "y", "prompt": "p",
                                                               "rubric": "r"}]}))
    assert [c.id for c in evals.load_cases([str(tmp_path)])] == ["y"]


def test_evaluate_version_records_report(store):
    from src.selfimprove.service import evaluate_version
    v = store.create_candidate("new")
    report = asyncio.run(evaluate_version(
        v["id"], generate=_gen({"new": "Canberra", "": "Canberra"}), judge=None))
    assert store.get_version(v["id"])["eval"]["passed"] == report["passed"]


# --- agent lockout ---------------------------------------------------------

class _Req:
    def __init__(self, headers=None, user=None):
        self.headers = headers or {}
        self.state = type("S", (), {"current_user": user})()


def test_human_admin_rejects_loopback_token():
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
    from routes.selfimprove_routes import require_human_admin
    with pytest.raises(HTTPException) as exc:
        require_human_admin(_Req(headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}))
    assert exc.value.status_code == 403


def test_human_admin_rejects_internal_user():
    from routes.selfimprove_routes import require_human_admin
    from src.owner_identity import INTERNAL_TOOL_USER
    with pytest.raises(HTTPException) as exc:
        require_human_admin(_Req(user=INTERNAL_TOOL_USER))
    assert exc.value.status_code == 403


def test_app_api_blocks_selfimprove_prefix():
    from src.tools.system import _APP_API_BLOCKLIST_PREFIXES
    assert any("/api/selfimprove/instructions/x/promote".startswith(p)
               for p in _APP_API_BLOCKLIST_PREFIXES)


def test_eval_fails_when_both_sides_error():
    # Regression: a dead model fails both sides equally; that must not "pass".
    async def generate(system_text, prompt):
        raise RuntimeError("connection refused")
    report = asyncio.run(evals.run_eval("new", "old", CASES, generate))
    assert not report["passed"]
    assert "generation(s) failed" in report["reasons"][0]


def test_eval_reports_missing_model_clearly():
    async def generate(system_text, prompt):
        raise RuntimeError("No LLM endpoint available for background task")
    report = asyncio.run(evals.run_eval("new", "old", CASES, generate))
    assert not report["passed"]
    assert report["reasons"] == [evals.NO_MODEL_REASON]


@pytest.mark.parametrize("reply,score", [
    ('{"score": 0.7, "why": "ok"}', 0.7),
    ('{"score": "0.6"}', 0.6),
    ('{"score": 8, "why": "good"}', 0.8),          # 0-10 scale
    ('{"score": 8/10}', 0.8),
    ('{"score": 85}', 0.85),                        # 0-100 scale
    ('{"score": 1}', 1.0),
])
def test_parse_score_rescales(reply, score):
    assert evals.parse_score(reply) == pytest.approx(score)


def test_parse_score_needs_a_score():
    with pytest.raises(ValueError, match="no score"):
        evals.parse_score("I'd say pretty good")


def test_eval_fails_when_the_judge_never_scores():
    cases = [evals.EvalCase(id="j", prompt="p", rubric="be good")]

    async def judge(rubric, prompt, reply):
        raise ValueError("judge returned no score")

    report = asyncio.run(evals.run_eval("new", "old", cases, _gen({"new": "a", "old": "b"}), judge))
    assert not report["passed"] and "no usable score" in report["reasons"][0]
    assert report["summary"]["judge_failures"] == 2


def test_eval_warns_when_the_judge_sometimes_fails():
    cases = [evals.EvalCase(id="j1", prompt="p1", rubric="r"), evals.EvalCase(id="j2", prompt="p2", rubric="r")]

    async def judge(rubric, prompt, reply):
        if prompt == "p2":
            raise ValueError("judge returned no score")
        return 0.8

    report = asyncio.run(evals.run_eval("new", "old", cases, _gen({"new": "a", "old": "b"}), judge))
    assert report["passed"] and report["summary"]["judged_pairs"] == 1
    assert "judge failed on 2" in report["warnings"][0]


@pytest.mark.parametrize("pattern", [r"(a+)+$", r"(\w*\s?)*x", r"(x+){2,}", r"(foo)\1", "a" * 301, "("])
def test_risky_or_bad_regexes_rejected(pattern):
    with pytest.raises(ValueError):
        evals.check_regex(pattern)
    with pytest.raises(ValueError):
        evals.validate_case({"id": "r", "prompt": "p", "checks": [{"type": "regex", "value": pattern}]})


@pytest.mark.parametrize("pattern", [r"verilator\s+--lint-only", r"(?i)lint(ing)?", r"(ab)+", r"^\d{3}-\d{4}$"])
def test_ordinary_regexes_allowed(pattern):
    evals.check_regex(pattern)


def test_run_check_refuses_unscreened_risky_regex_quickly():
    import time
    started = time.monotonic()
    assert evals.run_check({"type": "regex", "value": r"(a+)+$"}, "a" * 40 + "!") is False
    assert time.monotonic() - started < 1


def test_bundled_cases_still_valid():
    assert len(evals.load_cases()) >= 1


def test_char_limit_checks_need_numbers():
    with pytest.raises(ValueError, match="needs a number"):
        evals.validate_case({"id": "m", "prompt": "p", "checks": [{"type": "max_chars", "value": "abc"}]})
    assert evals.run_check({"type": "max_chars", "value": "abc"}, "x") is False   # never raises
    assert evals.run_check({"type": "min_chars", "value": "2"}, "xyz") is True
