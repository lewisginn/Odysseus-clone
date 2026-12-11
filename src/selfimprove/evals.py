"""Eval harness gating instruction rewrites (FORK_NOTES.md, milestone 2).

A case is a fixed prompt plus deterministic checks and an optional rubric for
an LLM judge. The candidate layer and the baseline (current live) layer each
answer every case at temperature 0. The candidate passes only if it does not
regress:

- no case that the baseline fully passed has a failing check under the candidate
- total failed checks do not exceed the baseline's
- mean judge score is not more than ``JUDGE_TOLERANCE`` below the baseline's

Cases live in ``resources/selfimprove/evals/*.json``, plus optional extra case
files in ``<data>/selfimprove/evals/``. ``generate`` and ``judge`` are injected,
so the harness runs offline in tests.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.constants import DATA_DIR
from src.selfimprove.jsonreply import strip_think

logger = logging.getLogger(__name__)

BUNDLED_EVALS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "resources", "selfimprove", "evals",
)
USER_EVALS_DIR = os.path.join(DATA_DIR, "selfimprove", "evals")
JUDGE_TOLERANCE = 0.05
NO_MODEL_MARKER = "No LLM endpoint available"
NO_MODEL_REASON = ("no model connected: add one with /setup in chat or in "
                   "Settings -> Add Models, then evaluate again")
CHECK_TYPES = {"contains", "not_contains", "regex", "not_regex", "max_chars", "min_chars"}

Generate = Callable[[str, str], Awaitable[str]]          # (system_text, prompt) -> reply
Judge = Callable[[str, str, str], Awaitable[float]]      # (rubric, prompt, reply) -> 0..1


@dataclass
class EvalCase:
    id: str
    prompt: str
    checks: List[Dict[str, Any]] = field(default_factory=list)
    rubric: str = ""


MAX_REGEX_CHARS = 300
MAX_REGEX_INPUT = 20_000
# A group that contains a quantifier and is itself repeated, e.g. (a+)+ or (\w*\s?)*:
# the shape behind catastrophic backtracking. Python's re has no timeout, and a
# research-drafted acceptance check runs on the event loop, so refuse these.
_NESTED_QUANT = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)\s*(?:[+*]|\{\d*,)")
_BACKREF = re.compile(r"\\[1-9]|\(\?P=")


def check_regex(pattern: str) -> None:
    """Raise ValueError if ``pattern`` is too long, invalid, or risks runaway backtracking."""
    pattern = str(pattern)
    if len(pattern) > MAX_REGEX_CHARS:
        raise ValueError(f"regex is longer than {MAX_REGEX_CHARS} characters")
    if _NESTED_QUANT.search(pattern):
        raise ValueError(f"regex repeats a repeated group (can run for ever): {pattern[:80]!r}")
    if _BACKREF.search(pattern):
        raise ValueError(f"regex backreferences are not allowed: {pattern[:80]!r}")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"bad regex {pattern[:80]!r}: {exc}") from None


def validate_case(raw: Dict[str, Any]) -> EvalCase:
    if not isinstance(raw, dict) or not raw.get("id") or not raw.get("prompt"):
        raise ValueError("eval case needs 'id' and 'prompt'")
    checks = raw.get("checks") or []
    for c in checks:
        if c.get("type") not in CHECK_TYPES:
            raise ValueError(f"case {raw['id']}: unknown check type {c.get('type')!r}")
        if c["type"] in ("regex", "not_regex"):
            check_regex(c.get("value", ""))
        if c["type"] in ("max_chars", "min_chars"):
            try:
                int(c.get("value"))
            except (TypeError, ValueError):
                raise ValueError(f"case {raw['id']}: {c['type']} needs a number") from None
    if not checks and not raw.get("rubric"):
        raise ValueError(f"case {raw['id']}: needs checks or a rubric")
    return EvalCase(id=str(raw["id"]), prompt=str(raw["prompt"]),
                    checks=list(checks), rubric=str(raw.get("rubric") or ""))


def _case_files(dirs: Optional[List[str]] = None) -> List[str]:
    """Case files in load order. The editor's file loads last, so its edits win."""
    out: List[str] = []
    for d in dirs or [BUNDLED_EVALS_DIR, USER_EVALS_DIR]:
        files = sorted(glob.glob(os.path.join(d, "*.json")))
        editor = [f for f in files if os.path.basename(f) == EDITOR_FILE]
        out += [f for f in files if f not in editor] + editor
    return out


def _read_entries(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    entries = data.get("cases", []) if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("'cases' must be a list")
    return entries


def load_cases(dirs: Optional[List[str]] = None) -> List[EvalCase]:
    return [c for c, _src in _load_with_source(dirs) if c is not None]


def _load_with_source(dirs: Optional[List[str]] = None):
    """[(case or None if disabled, source path)] after overrides, in id order of first sight."""
    cases: Dict[str, Any] = {}
    for path in _case_files(dirs):
        try:
            entries = _read_entries(path)
        except (OSError, ValueError) as exc:
            logger.warning("Skipping eval file %s: %s", path, exc)
            continue
        for raw in entries:
            try:
                if isinstance(raw, dict) and raw.get("disabled") and raw.get("id"):
                    cases[str(raw["id"])] = (None, path)   # switched off by a later file
                    continue
                case = validate_case(raw)
                cases[case.id] = (case, path)  # later files override by id
            except ValueError as exc:
                logger.warning("Skipping a case in %s: %s", path, exc)
    return list(cases.values())


# -- the case editor (Self-Improve -> Evals) ----------------------------------
# Edits from the UI go to one managed file in the user evals dir. Bundled cases
# are never written; a case with the same id overrides one, and a
# {"id": ..., "disabled": true} entry switches one off.

EDITOR_FILE = "editor.json"
MAX_EDITOR_CASES = 200
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def editor_path() -> str:
    return os.path.join(USER_EVALS_DIR, EDITOR_FILE)


def _bundled_ids() -> Dict[str, EvalCase]:
    return {c.id: c for c in load_cases([BUNDLED_EVALS_DIR])}


def list_cases_detailed() -> List[Dict[str, Any]]:
    """Every case the harness knows, with where it comes from and whether it is on."""
    bundled = _bundled_ids()
    editor = os.path.abspath(editor_path())
    out = []
    for case, path in _load_with_source():
        source = ("editor" if os.path.abspath(path) == editor
                  else "bundled" if os.path.dirname(os.path.abspath(path)) == os.path.abspath(BUNDLED_EVALS_DIR)
                  else "file")
        if case is None:
            continue
        out.append({**case.__dict__, "source": source, "file": os.path.basename(path),
                    "overrides_bundled": source != "bundled" and case.id in bundled, "enabled": True})
    shown = {c["id"] for c in out}
    for cid, case in bundled.items():   # switched-off bundled cases stay listed, so they can come back
        if cid not in shown:
            out.append({**case.__dict__, "source": "bundled", "file": os.path.basename(BUNDLED_EVALS_DIR),
                        "overrides_bundled": False, "enabled": False})
    return out


def _read_editor() -> List[Dict[str, Any]]:
    try:
        return [e for e in _read_entries(editor_path()) if isinstance(e, dict) and e.get("id")]
    except FileNotFoundError:
        return []


def _write_editor(entries: List[Dict[str, Any]]) -> None:
    os.makedirs(USER_EVALS_DIR, exist_ok=True)
    tmp = editor_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"description": "Managed by Self-Improve -> Evals. Edit there, or by hand while the "
                                  "app is stopped.", "cases": entries}, f, indent=2)
    os.replace(tmp, editor_path())


def save_case(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Add or replace a case in the editor file (validated first)."""
    cid = str((raw or {}).get("id") or "").strip()
    if not _ID_RE.match(cid):
        raise ValueError("id: letters, digits, '.', '_' or '-', up to 80 characters")
    if len(str(raw.get("prompt") or "")) > 4000 or len(str(raw.get("rubric") or "")) > 2000:
        raise ValueError("prompt or rubric is too long")
    if len(raw.get("checks") or []) > 20:
        raise ValueError("at most 20 checks per case")
    case = validate_case({"id": cid, "prompt": raw.get("prompt"), "checks": raw.get("checks") or [],
                          "rubric": raw.get("rubric") or ""})
    entry = {"id": case.id, "prompt": case.prompt, "checks": case.checks, "rubric": case.rubric}
    entries = [e for e in _read_editor() if e["id"] != cid]
    if len(entries) >= MAX_EDITOR_CASES:
        raise ValueError(f"at most {MAX_EDITOR_CASES} cases in the editor")
    _write_editor(entries + [entry])
    return entry


def set_case_enabled(cid: str, enabled: bool) -> None:
    """Switch a bundled case off (or back on). Editor cases are deleted instead."""
    if cid not in _bundled_ids():
        raise KeyError(cid)
    entries = [e for e in _read_editor() if not (e["id"] == cid and e.get("disabled"))]
    if not enabled:
        entries = [e for e in entries if e["id"] != cid] + [{"id": cid, "disabled": True}]
    _write_editor(entries)


def delete_case(cid: str) -> None:
    """Remove the editor's entry for an id (a bundled case it overrode comes back)."""
    entries = _read_editor()
    kept = [e for e in entries if e["id"] != cid]
    if len(kept) == len(entries):
        raise KeyError(cid)
    _write_editor(kept)


def run_check(check: Dict[str, Any], reply: str) -> bool:
    kind, value = check["type"], check.get("value", "")
    low = reply.lower()
    if kind == "contains":
        return str(value).lower() in low
    if kind == "not_contains":
        return str(value).lower() not in low
    if kind in ("regex", "not_regex"):
        try:
            check_regex(value)          # cases from older files were never screened
        except ValueError:
            return False
        found = re.search(str(value), reply[:MAX_REGEX_INPUT], re.I | re.M) is not None
        return found if kind == "regex" else not found
    if kind in ("max_chars", "min_chars"):
        try:
            limit = int(value)
        except (TypeError, ValueError):
            return False
        return len(reply) <= limit if kind == "max_chars" else len(reply) >= limit
    return False


async def _score_side(system_text: str, case: EvalCase, generate: Generate,
                      judge: Optional[Judge]) -> Dict[str, Any]:
    try:
        reply = await generate(system_text, case.prompt)
        error = None
    except Exception as exc:  # a crashed generation counts as failing every check
        reply, error = "", f"{type(exc).__name__}: {exc}"
    checks = [{"check": c, "passed": (error is None and run_check(c, reply))} for c in case.checks]
    score = None
    judge_error = None
    if case.rubric and judge is not None and error is None:
        try:
            score = max(0.0, min(1.0, float(await judge(case.rubric, case.prompt, reply))))
        except Exception as exc:
            judge_error = f"{type(exc).__name__}: {exc}"[:300]
            logger.warning("Judge failed on case %s: %s", case.id, exc)
    return {"reply": reply[:4000], "error": error, "checks": checks,
            "failed": sum(1 for c in checks if not c["passed"]), "judge": score,
            "judge_error": judge_error}


def _mean(values: List[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


async def run_eval(candidate_text: str, baseline_text: str, cases: List[EvalCase],
                   generate: Generate, judge: Optional[Judge] = None) -> Dict[str, Any]:
    started = time.time()
    results = []
    for case in cases:
        cand = await _score_side(candidate_text, case, generate, judge)
        base = await _score_side(baseline_text, case, generate, judge)
        regressed = base["failed"] == 0 and cand["failed"] > 0
        results.append({"id": case.id, "candidate": cand, "baseline": base, "regressed": regressed})

    cand_failed = sum(r["candidate"]["failed"] for r in results)
    base_failed = sum(r["baseline"]["failed"] for r in results)
    # Compare judge means only over cases both sides were scored on.
    paired = [(r["candidate"]["judge"], r["baseline"]["judge"]) for r in results
              if r["candidate"]["judge"] is not None and r["baseline"]["judge"] is not None]
    cand_judge = _mean([p[0] for p in paired])
    base_judge = _mean([p[1] for p in paired])

    reasons = []
    if not cases:
        reasons.append("no eval cases loaded")
    # A failed generation proves nothing about either side, so any error fails
    # the run. Without this, a dead model fails both sides equally and the
    # candidate would "pass" with no regressions.
    errors = [side["error"] for r in results for side in (r["candidate"], r["baseline"])
              if side["error"]]
    if errors:
        if any(NO_MODEL_MARKER in e for e in errors):
            reasons.append(NO_MODEL_REASON)
        else:
            reasons.append(f"{len(errors)} generation(s) failed, e.g. {errors[0][:200]}")
    regressions = [r["id"] for r in results if r["regressed"]]
    if regressions:
        reasons.append("regressed cases: " + ", ".join(regressions))
    if cand_failed > base_failed:
        reasons.append(f"more failed checks ({cand_failed} vs {base_failed})")
    if cand_judge is not None and base_judge is not None and cand_judge < base_judge - JUDGE_TOLERANCE:
        reasons.append(f"judge score dropped ({cand_judge:.2f} vs {base_judge:.2f})")
    # Rubric cases only count if the judge actually scored them. If it scored
    # none, the run checked keywords only: say so and fail rather than pass blind.
    judged_cases = [r for r in results if r["candidate"].get("judge_error") is not None
                    or r["candidate"]["judge"] is not None]
    judge_errors = [side["judge_error"] for r in results for side in (r["candidate"], r["baseline"])
                    if side.get("judge_error")]
    warnings = []
    if judged_cases and not paired and not errors:
        reasons.append(f"the judge returned no usable score ({judge_errors[0] if judge_errors else 'no reply'})")
    elif judge_errors:
        warnings.append(f"judge failed on {len(judge_errors)} reply(ies), e.g. {judge_errors[0]}")

    return {
        "passed": not reasons,
        "reasons": reasons,
        "warnings": warnings,
        "summary": {
            "cases": len(cases), "candidate_failed_checks": cand_failed,
            "baseline_failed_checks": base_failed,
            "candidate_judge": cand_judge, "baseline_judge": base_judge,
            "judged_pairs": len(paired), "judge_failures": len(judge_errors),
        },
        "results": results,
        "duration_s": round(time.time() - started, 2),
        "ran_at": int(started),
    }


# -- default model-backed generate / judge ----------------------------------

def _bg_overrides(job: Optional[str] = None) -> Dict[str, str]:
    """Model/host for a background job: per-job setting, shared setting, ODYSSEUS_BG_* (bgmodel.py)."""
    from src.selfimprove.bgmodel import overrides
    return overrides(job)


def model_generate(owner: Optional[str] = None) -> Generate:
    from src.selfimprove.bgmodel import tracked
    from src.task_endpoint import task_llm_call_async

    async def _generate(system_text: str, prompt: str) -> str:
        messages = []
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": prompt})
        reply = await tracked("evals", task_llm_call_async(
            messages, owner=owner, temperature=0, max_tokens=1200, **_bg_overrides("evals")))
        # Checks and the judge grade the answer, not the model's reasoning.
        return strip_think(reply)

    return _generate


_JUDGE_PROMPT = (
    "You grade one assistant reply against a rubric. Reply with JSON only: "
    '{"score": <number 0..1>, "why": "<one sentence>"}.\n\n'
    "Rubric:\n{rubric}\n\nUser prompt:\n{prompt}\n\nAssistant reply:\n{reply}"
)
_SCORE_RE = re.compile(r'"score"\s*:\s*"?([0-9]*\.?[0-9]+)\s*(?:/\s*(10|100))?')


def parse_score(text: str) -> float:
    """A 0..1 score from a judge reply. Local models often answer on a 0-10 or
    0-100 scale ("score": 8, or "8/10"); clamping those would read as a perfect 1."""
    m = _SCORE_RE.search(str(text or ""))
    if not m:
        raise ValueError("judge returned no score")
    value = float(m.group(1))
    if m.group(2):
        value /= float(m.group(2))
    elif value > 1:
        value = value / 10 if value <= 10 else value / 100
    return max(0.0, min(1.0, value))


def model_judge(owner: Optional[str] = None) -> Judge:
    from src.selfimprove.bgmodel import tracked
    from src.task_endpoint import task_llm_call_async

    async def _judge(rubric: str, prompt: str, reply: str) -> float:
        content = _JUDGE_PROMPT.replace("{rubric}", rubric).replace(
            "{prompt}", prompt).replace("{reply}", reply)
        out = await tracked("evals", task_llm_call_async(
            [{"role": "user", "content": content}], owner=owner, temperature=0, max_tokens=200,
            **_bg_overrides("evals")))
        return parse_score(strip_think(out))

    return _judge
