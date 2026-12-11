"""Scheduled-task actions for self-improvement (FORK_NOTES.md).

``register`` is called once from ``src/builtin_actions.py`` so the actions
appear in the Tasks UI like any built-in. All of them are admin-only (see
``src/task_action_policy.py``).
"""

from __future__ import annotations

from typing import Tuple

ACTION_INFO = {
    "selfimprove_rewrite": (
        "Self-Improve: review new thumbs up/down feedback, draft a revised instruction "
        "layer, run the eval harness, and promote it only if it passes (never when pinned)."
    ),
    "selfimprove_research": (
        "Self-Improve: read-only web research for tools, skills and MCP servers the app could "
        "add; drafts up to 3 proposals into Suggestions. Nothing runs until you approve one. "
        "Optional kwarg: focus."
    ),
    "selfimprove_deep_dive": (
        "Self-Improve: one multi-round, read-only deep research run (upstream Deep Research) "
        "on a focus, then up to 3 proposals drafted from its report into Suggestions. Takes up "
        "to 15 minutes; schedule it weekly. Optional kwarg: focus."
    ),
    "selfimprove_queue": (
        "Self-Improve: work through approved proposals one at a time. Each runs on its own git "
        "branch and worktree, must pass the policy, syntax, test and eval gates, and only then "
        "fast-forwards the integration branch. Failures stay unmerged and the queue continues."
    ),
}


async def action_selfimprove_rewrite(owner: str = "", **kwargs) -> Tuple[str, bool]:
    from src.builtin_actions import TaskNoop
    from src.selfimprove.service import run_rewrite

    result = await run_rewrite(owner or None, model=kwargs.get("model"),
                               endpoint_url=kwargs.get("endpoint_url"))
    status = result["status"]
    if status == "skipped":
        raise TaskNoop(result["message"])
    ok = status in {"no_change", "refused", "rejected", "candidate", "promoted"}
    return f"Rewrite cycle: {status}. {result['message']}", ok


async def action_selfimprove_research(owner: str = "", **kwargs) -> Tuple[str, bool]:
    from src.builtin_actions import TaskNoop
    from src.selfimprove.service import run_research

    result = await run_research(owner or None, focus=kwargs.get("focus"),
                                model=kwargs.get("model"), endpoint_url=kwargs.get("endpoint_url"))
    if result["status"] == "nothing_new":
        raise TaskNoop(result["message"])
    return f"Research: {result['message']}", result["status"] == "created"


async def action_selfimprove_deep_dive(owner: str = "", **kwargs) -> Tuple[str, bool]:
    from src.builtin_actions import TaskNoop
    from src.selfimprove.service import run_deep_dive

    result = await run_deep_dive(owner or None, focus=kwargs.get("focus"),
                                 model=kwargs.get("model"), endpoint_url=kwargs.get("endpoint_url"))
    if result["status"] == "nothing_new":
        raise TaskNoop(result["message"])
    return f"Deep dive: {result['message']}", result["status"] == "created"


async def action_selfimprove_queue(owner: str = "", **kwargs) -> Tuple[str, bool]:
    from src.builtin_actions import TaskNoop
    from src.selfimprove.runner import run_queue

    result = await run_queue(owner=owner or None, max_items=kwargs.get("max_items"))
    if not result["ran"]:
        raise TaskNoop(f"Queue {result['status']}: nothing to run")
    ok = sum(1 for r in result["ran"] if r["ok"])
    failed = len(result["ran"]) - ok
    return f"Queue: {ok} merged, {failed} failed ({result['status']}).", failed == 0


ACTIONS = {
    "selfimprove_rewrite": action_selfimprove_rewrite,
    "selfimprove_research": action_selfimprove_research,
    "selfimprove_deep_dive": action_selfimprove_deep_dive,
    "selfimprove_queue": action_selfimprove_queue,
}


def register(actions: dict, info: dict) -> None:
    for name, fn in ACTIONS.items():
        actions.setdefault(name, fn)
    for name, text in ACTION_INFO.items():
        info.setdefault(name, text)
