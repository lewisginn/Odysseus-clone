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


def validate_case(raw: Dict[str, Any]) -> EvalCase:
    if not isinstance(raw, dict) or not raw.get("id") or not raw.get("prompt"):
        raise ValueError("eval case needs 'id' and 'prompt'")
    checks = raw.get("checks") or []
    for c in checks:
        if c.get("type") not in CHECK_TYPES:
            raise ValueError(f"case {raw['id']}: unknown check type {c.get('type')!r}")
        if c["type"] in ("regex", "not_regex"):
            re.compile(str(c.get("value", "")))
    if not checks and not raw.get("rubric"):
        raise ValueError(f"case {raw['id']}: needs checks or a rubric")
    return EvalCase(id=str(raw["id"]), prompt=str(raw["prompt"]),
                    checks=list(checks), rubric=str(raw.get("rubric") or ""))


def load_cases(dirs: Optional[List[str]] = None) -> List[EvalCase]:
    cases: Dict[str, EvalCase] = {}
    for d in dirs or [BUNDLED_EVALS_DIR, USER_EVALS_DIR]:
        for path in sorted(glob.glob(os.path.join(d, "*.json"))):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                for raw in data.get("cases", []) if isinstance(data, dict) else data:
                    case = validate_case(raw)
                    cases[case.id] = case  # later dirs override by id
            except (OSError, ValueError) as exc:
                logger.warning("Skipping eval file %s: %s", path, exc)
    return list(cases.values())


def run_check(check: Dict[str, Any], reply: str) -> bool:
    kind, value = check["type"], check.get("value", "")
    low = reply.lower()
    if kind == "contains":
        return str(value).lower() in low
    if kind == "not_contains":
        return str(value).lower() not in low
    if kind == "regex":
        return re.search(str(value), reply, re.I | re.M) is not None
    if kind == "not_regex":
        return re.search(str(value), reply, re.I | re.M) is None
    if kind == "max_chars":
        return len(reply) <= int(value)
    if kind == "min_chars":
        return len(reply) >= int(value)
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
    if case.rubric and judge is not None and error is None:
        try:
            score = max(0.0, min(1.0, float(await judge(case.rubric, case.prompt, reply))))
        except Exception as exc:
            logger.warning("Judge failed on case %s: %s", case.id, exc)
    return {"reply": reply[:4000], "error": error, "checks": checks,
            "failed": sum(1 for c in checks if not c["passed"]), "judge": score}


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

    return {
        "passed": not reasons,
        "reasons": reasons,
        "summary": {
            "cases": len(cases), "candidate_failed_checks": cand_failed,
            "baseline_failed_checks": base_failed,
            "candidate_judge": cand_judge, "baseline_judge": base_judge,
        },
        "results": results,
        "duration_s": round(time.time() - started, 2),
        "ran_at": int(started),
    }


# -- default model-backed generate / judge ----------------------------------

def _bg_overrides() -> Dict[str, str]:
    """Background-worker model/host (milestone 7 hook). Unset = the shared
    background-task model chain."""
    out = {}
    url = (os.getenv("ODYSSEUS_BG_ENDPOINT") or "").strip()
    model = (os.getenv("ODYSSEUS_BG_MODEL") or "").strip()
    if url:
        out["override_url"] = url
    if model:
        out["override_model"] = model
    return out


def model_generate(owner: Optional[str] = None) -> Generate:
    from src.task_endpoint import task_llm_call_async

    async def _generate(system_text: str, prompt: str) -> str:
        messages = []
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": prompt})
        return await task_llm_call_async(messages, owner=owner, temperature=0,
                                         max_tokens=1200, **_bg_overrides())

    return _generate


_JUDGE_PROMPT = (
    "You grade one assistant reply against a rubric. Reply with JSON only: "
    '{"score": <number 0..1>, "why": "<one sentence>"}.\n\n'
    "Rubric:\n{rubric}\n\nUser prompt:\n{prompt}\n\nAssistant reply:\n{reply}"
)
_SCORE_RE = re.compile(r'"score"\s*:\s*([0-9]*\.?[0-9]+)')


def model_judge(owner: Optional[str] = None) -> Judge:
    from src.task_endpoint import task_llm_call_async

    async def _judge(rubric: str, prompt: str, reply: str) -> float:
        content = _JUDGE_PROMPT.replace("{rubric}", rubric).replace(
            "{prompt}", prompt).replace("{reply}", reply)
        out = await task_llm_call_async([{"role": "user", "content": content}], owner=owner,
                                        temperature=0, max_tokens=200, **_bg_overrides())
        m = _SCORE_RE.search(str(out))
        if not m:
            raise ValueError("judge returned no score")
        return float(m.group(1))

    return _judge
