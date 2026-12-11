"""Per-proposal acceptance checks (roadmap item 3).

A proposal can say how to tell that it works, in a fenced ``checks`` block in
its plan. Because the block is part of the plan, it is covered by the approval
hash: you approve the checks along with the plan, and the runner fails the item
if any of them fails.

    ```checks
    [
      {"id": "lint-hint", "prompt": "How do I lint my SystemVerilog?",
       "checks": [{"type": "contains", "value": "verilator --lint-only"}]},
      {"id": "parse-vcd", "tool": "parse_vcd", "arguments": {"path": "tests/data/a.vcd"},
       "checks": [{"type": "contains", "value": "clk"}]}
    ]
    ```

* **Prompt checks** (``prompt``) are eval cases (``checks`` and/or ``rubric``,
  as in ``resources/selfimprove/evals``) that the live instructions plus the
  new skill must pass outright, not just "not regress". Skill items only.
* **Tool checks** (``tool``) call one tool of a new MCP server with
  ``arguments`` and apply ``checks`` to the text it returns. The call must not
  be an error. MCP items only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

from src.selfimprove.evals import CHECK_TYPES, EvalCase, run_check, validate_case

BLOCK_RE = re.compile(r"^```checks[ \t]*\n(.*?)\n```[ \t]*$", re.S | re.M)
MAX_CHECKS = 10
ACCEPT_JUDGE = 0.6          # rubric score a prompt check must reach
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class AcceptanceError(ValueError):
    pass


@dataclass
class ToolCheck:
    id: str
    tool: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    checks: List[Dict[str, Any]] = field(default_factory=list)

    def as_call(self) -> Dict[str, Any]:
        return {"id": self.id, "tool": self.tool, "arguments": self.arguments}


@dataclass
class Acceptance:
    prompts: List[EvalCase] = field(default_factory=list)
    tools: List[ToolCheck] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.prompts or self.tools)


def _validate_checks(item_id: str, checks: Any) -> List[Dict[str, Any]]:
    if not isinstance(checks, list):
        raise AcceptanceError(f"{item_id}: 'checks' must be a list")
    for c in checks:
        if not isinstance(c, dict) or c.get("type") not in CHECK_TYPES:
            raise AcceptanceError(f"{item_id}: unknown check {c!r}; types: {', '.join(sorted(CHECK_TYPES))}")
        if c["type"] in ("regex", "not_regex"):
            try:
                re.compile(str(c.get("value", "")))
            except re.error as exc:
                raise AcceptanceError(f"{item_id}: bad regex ({exc})") from exc
        if c["type"] in ("max_chars", "min_chars"):
            try:
                int(c.get("value"))
            except (TypeError, ValueError) as exc:
                raise AcceptanceError(f"{item_id}: {c['type']} needs a number") from exc
    return list(checks)


def parse(plan: str) -> Acceptance:
    """Read the plan's ``checks`` block. No block means no checks. Raises on a bad block."""
    blocks = BLOCK_RE.findall(plan or "")
    if not blocks:
        return Acceptance()
    if len(blocks) > 1:
        raise AcceptanceError("put all acceptance checks in one ```checks block")
    try:
        data = json.loads(blocks[0])
    except ValueError as exc:
        raise AcceptanceError(f"the ```checks block is not valid JSON ({exc})") from exc
    if isinstance(data, dict):
        data = data.get("checks", data.get("cases"))
    if not isinstance(data, list) or not data:
        raise AcceptanceError("the ```checks block must be a non-empty JSON list")
    if len(data) > MAX_CHECKS:
        raise AcceptanceError(f"at most {MAX_CHECKS} acceptance checks")
    out = Acceptance()
    seen = set()
    for raw in data:
        if not isinstance(raw, dict) or not raw.get("id"):
            raise AcceptanceError("each acceptance check needs an 'id'")
        cid = str(raw["id"])[:80]
        if cid in seen:
            raise AcceptanceError(f"duplicate check id {cid!r}")
        seen.add(cid)
        if "tool" in raw:
            tool = str(raw.get("tool") or "")
            if not TOOL_NAME_RE.match(tool):
                raise AcceptanceError(f"{cid}: bad tool name {tool!r}")
            args = raw.get("arguments") or {}
            if not isinstance(args, dict):
                raise AcceptanceError(f"{cid}: 'arguments' must be an object")
            if len(json.dumps(args)) > 4000:
                raise AcceptanceError(f"{cid}: arguments are too large")
            out.tools.append(ToolCheck(cid, tool, args, _validate_checks(cid, raw.get("checks") or [])))
        else:
            try:
                out.prompts.append(validate_case({**raw, "id": cid}))
            except (ValueError, re.error) as exc:
                raise AcceptanceError(str(exc)) from exc
    return out


def check_kind(acc: Acceptance, kind: str) -> None:
    """Prompt checks only make sense for skills, tool checks only for MCP servers."""
    if acc.prompts and kind != "skill":
        raise AcceptanceError("prompt checks need a skill proposal (they test the assistant's answers)")
    if acc.tools and kind != "mcp":
        raise AcceptanceError("tool checks need an mcp proposal (they call the new server's tools)")


def validate_plan(plan: str, kind: str) -> Acceptance:
    acc = parse(plan)
    check_kind(acc, kind)
    return acc


# -- running and judging ------------------------------------------------------

async def run_prompt_checks(candidate_text: str, cases: List[EvalCase], generate, judge) -> Dict[str, Any]:
    """Score only the candidate: acceptance asks "does it work", not "is it no worse"."""
    from src.selfimprove.evals import _score_side
    results = [{"id": c.id, "candidate": await _score_side(candidate_text, c, generate, judge)}
               for c in cases]
    return {"results": results}


def _describe(checks: List[Dict[str, Any]]) -> str:
    return ", ".join("%s %r" % (c["type"], c.get("value")) for c in checks)


def judge_prompt_results(report: Dict[str, Any]) -> List[str]:
    """Failures among prompt checks, from an evals.run_eval report (candidate side only)."""
    problems = []
    for r in report.get("results", []):
        cand = r["candidate"]
        if cand.get("error"):
            problems.append(f"{r['id']}: generation failed ({cand['error'][:150]})")
            continue
        bad = [c["check"] for c in cand.get("checks", []) if not c["passed"]]
        if bad:
            problems.append(f"{r['id']}: failed " + _describe(bad))
        if cand.get("judge_error"):
            problems.append(f"{r['id']}: the judge gave no score ({cand['judge_error'][:150]})")
        elif cand.get("judge") is not None and cand["judge"] < ACCEPT_JUDGE:
            problems.append(f"{r['id']}: judge score {cand['judge']:.2f} < {ACCEPT_JUDGE}")
    return problems


def judge_tool_results(checks: List[ToolCheck], calls: List[Dict[str, Any]]) -> List[str]:
    """Failures among tool checks, given the driver's ``calls`` output."""
    by_id = {c.get("id"): c for c in calls}
    problems = []
    for tc in checks:
        res = by_id.get(tc.id)
        if res is None:
            problems.append(f"{tc.id}: {tc.tool} was not called")
            continue
        if res.get("error"):
            problems.append(f"{tc.id}: {tc.tool} raised {str(res['error'])[:200]}")
            continue
        if res.get("is_error"):
            problems.append(f"{tc.id}: {tc.tool} returned an error: {str(res.get('text'))[:200]}")
            continue
        text = str(res.get("text") or "")
        bad = [c for c in tc.checks if not run_check(c, text)]
        if bad:
            problems.append(f"{tc.id}: {tc.tool} output failed " + _describe(bad))
    return problems
