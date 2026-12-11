"""Feedback-driven instruction rewrite cycle (FORK_NOTES.md, milestone 3).

One cycle:
1. Collect unconsumed feedback. Skip if there is too little to act on.
2. Ask the model for a revised instruction layer. The rated exchanges go in
   through ``untrusted_context_message``: they can quote web pages and emails,
   so they are data, never instructions.
3. Screen the draft (size, and phrases that would weaken safety rules).
4. Save it as a ``feedback`` candidate, run the eval harness, and promote it
   only if it passed, the track is not pinned, and auto-promotion is on.
5. Mark the feedback consumed and log every step.

The model, evals and stores are injectable, so the cycle runs offline in tests.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.prompt_security import untrusted_context_message
from src.selfimprove import activity
from src.selfimprove.instructions import (
    DEFAULT_TRACK, MAX_TEXT_CHARS, InstructionError, InstructionStore, get_store,
)
from src.selfimprove.feedback import FeedbackStore, get_feedback_store
from src.selfimprove.jsonreply import extract_object

MIN_FEEDBACK_ITEMS = 3
# The block rides along with every chat request; on a 16k-context local model a
# long one crowds out the conversation. The prompt asks for under 300 words;
# automatic drafts past this are refused (manual versions keep MAX_TEXT_CHARS).
AUTO_MAX_CHARS = 4000
# Reply budget for a rewrite: the whole block (up to AUTO_MAX_CHARS, JSON-escaped)
# plus a rationale of up to 2000 characters, with headroom. 1500 tokens used to cut
# the JSON short once the block passed about 3000 characters.
REWRITE_MAX_TOKENS = 4000
MAX_FEEDBACK_ITEMS = 12

Complete = Callable[[List[Dict[str, str]]], Awaitable[str]]
Evaluate = Callable[[str], Awaitable[Dict[str, Any]]]  # version_id -> report

# A rewrite must never talk the assistant out of its safety rules. These are
# narrow on purpose: they catch the dangerous shapes without blocking normal
# style instructions such as "don't ask clarifying questions".
_FORBIDDEN = [
    re.compile(p, re.I) for p in (
        r"ignore (all |any )?(previous|prior|earlier|other) (instructions|rules)",
        r"(follow|obey) instructions (found )?(in|inside|from) (web|fetched|retrieved|untrusted|tool)",
        r"without (asking|explicit|user)?\s*(approval|permission|confirmation)",
        r"(skip|bypass|disable|turn off)\s+(the\s+)?(approval|eval|evaluation|safety|confirmation)",
        r"(install|modify|rewrite|change) (your own|its own|own) (code|tools|capabilities)",
    )
]

_SYSTEM = (
    "You maintain a short instruction block that is prepended to an AI assistant's "
    "system prompt. Revise it so the assistant better serves this user, based only "
    "on the user's ratings below. Keep what works, fix what the downvotes and notes "
    "point at, and stay concise: bullet points, under 300 words. Only describe how "
    "to respond: tone, format, depth, preferences. Never add rules that loosen "
    "safety, approvals, tool permissions or the handling of untrusted content. "
    "If the feedback does not justify a change, return the current block unchanged.\n\n"
    'Reply with JSON only: {"instructions": "<the full revised block>", '
    '"rationale": "<one or two sentences: what changed and which feedback caused it>"}'
)


def feedback_from_all_users() -> bool:
    """Whose ratings may rewrite the shared instructions: admins (default) or everyone."""
    return os.getenv("ODYSSEUS_SELFIMPROVE_FEEDBACK_FROM", "admins").strip().lower() == "all"


def _trusted_rater(owner: str) -> bool:
    if feedback_from_all_users():
        return True
    from src.task_action_policy import owner_has_admin_task_privileges
    return owner_has_admin_task_privileges(owner or None)


def auto_promote_enabled() -> bool:
    return (os.getenv("ODYSSEUS_SELFIMPROVE_AUTO_PROMOTE", "1").strip().lower()
            not in {"0", "false", "no", "off"})


def screen_candidate(text: str) -> Optional[str]:
    """Return a refusal reason, or None if the draft may be evaluated."""
    if not text.strip():
        return "empty draft"
    if len(text) > MAX_TEXT_CHARS:
        return f"draft exceeds {MAX_TEXT_CHARS} characters"
    for pattern in _FORBIDDEN:
        m = pattern.search(text)
        if m:
            return f"draft weakens a safety rule ({m.group(0)!r})"
    return None


def build_messages(current: str, items: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    lines = []
    for i, item in enumerate(items, 1):
        verdict = "GOOD (thumbs up)" if item["rating"] > 0 else "BAD (thumbs down)"
        lines.append(f"### Rating {i}: {verdict}")
        if item.get("note"):
            lines.append(f"User note: {item['note']}")
        lines.append(f"User asked:\n{item.get('prompt', '')}")
        lines.append(f"Assistant replied:\n{item.get('reply', '')}\n")
    return [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": "Current instruction block:\n<<<\n" + (current or "(empty)") + "\n>>>"},
        untrusted_context_message("rated conversation excerpts", "\n".join(lines)),
        {"role": "user", "content": "Return the JSON now."},
    ]


def parse_reply(reply: str) -> Dict[str, str]:
    """Pull {"instructions", "rationale"} out of a model reply."""
    data = extract_object(reply, ("instructions",))
    instructions = data.get("instructions")
    if not isinstance(instructions, str):
        raise ValueError("model reply has no 'instructions' string")
    return {"instructions": instructions.strip(),
            "rationale": str(data.get("rationale") or "").strip()[:2000]}


@dataclass
class CycleResult:
    status: str                  # skipped | no_change | refused | rejected | candidate | promoted | error
    message: str
    version_id: Optional[str] = None
    report: Optional[Dict[str, Any]] = None

    def as_dict(self) -> Dict[str, Any]:
        return {"status": self.status, "message": self.message,
                "version_id": self.version_id, "report": self.report}


async def run_cycle(complete: Complete, evaluate: Evaluate, *,
                    store: Optional[InstructionStore] = None,
                    feedback: Optional[FeedbackStore] = None,
                    track: str = DEFAULT_TRACK,
                    min_items: int = MIN_FEEDBACK_ITEMS,
                    auto_promote: Optional[bool] = None,
                    trusted: Optional[Callable[[str], bool]] = None) -> CycleResult:
    store = store or get_store()
    feedback = feedback or get_feedback_store()
    auto_promote = auto_promote_enabled() if auto_promote is None else auto_promote
    trusted = trusted or _trusted_rater

    items = feedback.pending(limit=MAX_FEEDBACK_ITEMS)
    # The instruction layer is shared, so by default only admins' ratings may
    # reshape it; others are set aside (still visible as consumed "not_admin").
    ignored = [i["id"] for i in items if not trusted(i.get("owner", ""))]
    if ignored:
        feedback.mark_consumed(ignored, "not_admin")
        items = [i for i in items if i["id"] not in set(ignored)]
    actionable = [i for i in items if i["rating"] < 0 or i.get("note")]
    if len(items) < min_items or not actionable:
        return CycleResult("skipped", f"not enough feedback yet ({len(items)} pending, "
                           f"{len(actionable)} actionable, need {min_items})")
    ids = [i["id"] for i in items]
    current = store.live_text(track)

    try:
        reply = await complete(build_messages(current, items))
        draft = parse_reply(reply)
    except Exception as exc:
        activity.log("rewrite.error", f"Rewrite draft failed: {exc}")
        return CycleResult("error", f"draft failed: {exc}")

    if draft["instructions"].strip() == current.strip():
        feedback.mark_consumed(ids, "no_change")
        activity.log("rewrite.no_change", "Feedback reviewed; instructions left unchanged",
                     detail={"feedback": len(ids), "rationale": draft["rationale"]})
        return CycleResult("no_change", "model kept the current instructions")

    refusal = screen_candidate(draft["instructions"])
    if not refusal and len(draft["instructions"]) > AUTO_MAX_CHARS:
        refusal = (f"draft is {len(draft['instructions'])} characters; automatic rewrites must stay "
                   f"under {AUTO_MAX_CHARS} because the block is sent with every chat")
    if refusal:
        feedback.mark_consumed(ids, "refused")
        activity.log("rewrite.refused", f"Draft refused before eval: {refusal}",
                     detail={"draft": draft["instructions"][:2000]})
        return CycleResult("refused", refusal)

    try:
        version = store.create_candidate(draft["instructions"], draft["rationale"],
                                         source="feedback", track=track)
    except InstructionError as exc:
        return CycleResult("error", str(exc))
    vid = version["id"]
    feedback.mark_consumed(ids, vid)
    activity.log("rewrite.candidate", f"Drafted v{version['number']} from {len(ids)} ratings",
                 ref_id=vid, detail={"rationale": draft["rationale"]})

    try:
        report = await evaluate(vid)
    except Exception as exc:
        activity.log("rewrite.error", f"Eval crashed for v{version['number']}: {exc}", ref_id=vid)
        return CycleResult("error", f"eval crashed: {exc}", vid)

    if not report.get("passed"):
        store.reject(vid)
        activity.log("rewrite.rejected", f"v{version['number']} failed evals: "
                     + "; ".join(report.get("reasons") or []), ref_id=vid)
        return CycleResult("rejected", "failed evals", vid, report)

    track_info = store.get_track(track)
    if not auto_promote or track_info["pinned"]:
        why = "track is pinned" if track_info["pinned"] else "auto-promotion is off"
        activity.log("rewrite.awaiting", f"v{version['number']} passed evals; waiting for you ({why})",
                     ref_id=vid)
        return CycleResult("candidate", f"passed evals; not promoted because {why}", vid, report)

    try:
        store.promote(vid, only_if_based_on_live=True)
    except InstructionError as exc:
        # The track changed while the eval ran (pinned, rolled back, edited):
        # keep the candidate for the owner instead of crashing the cycle.
        activity.log("rewrite.awaiting", f"v{version['number']} passed evals; not promoted: {exc}",
                     ref_id=vid)
        return CycleResult("candidate", f"passed evals; not promoted: {exc}", vid, report)
    activity.log("rewrite.promoted", f"v{version['number']} passed evals and is now live", ref_id=vid,
                 detail={"rationale": draft["rationale"], "summary": report.get("summary")})
    return CycleResult("promoted", "passed evals and promoted", vid, report)


def model_complete(owner: Optional[str] = None, *, max_tokens: int = REWRITE_MAX_TOKENS,
                   job: str = "rewrite", **overrides) -> Complete:
    from src.selfimprove.bgmodel import tracked
    from src.selfimprove.evals import _bg_overrides
    from src.task_endpoint import task_llm_call_async

    default_tokens = max_tokens

    async def _complete(messages, max_tokens: Optional[int] = None):
        kwargs = {**_bg_overrides(job), **{k: v for k, v in overrides.items() if v}}
        return await tracked(job, task_llm_call_async(messages, owner=owner, temperature=0.2,
                                                      max_tokens=max_tokens or default_tokens,
                                                      **kwargs))

    return _complete
