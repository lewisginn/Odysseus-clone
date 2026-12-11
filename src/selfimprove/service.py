"""Glue shared by routes and scheduled actions (FORK_NOTES.md)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.selfimprove import evals as evals_mod
from src.selfimprove import rewrite as rewrite_mod
from src.selfimprove.instructions import get_store


async def evaluate_version(version_id: str, *, generate=None, judge=None,
                           owner: Optional[str] = None) -> Dict[str, Any]:
    """Run the eval harness for a candidate against the current live layer."""
    store = get_store()
    version = store.get_version(version_id)
    baseline = store.live_text(version["track"])
    report = await evals_mod.run_eval(
        version["text"], baseline, evals_mod.load_cases(),
        generate or evals_mod.model_generate(owner),
        judge if judge is not None else evals_mod.model_judge(owner),
    )
    store.record_eval(version_id, report)
    return report


async def run_rewrite(owner: Optional[str] = None, *, min_items: Optional[int] = None,
                      model: Optional[str] = None, endpoint_url: Optional[str] = None
                      ) -> Dict[str, Any]:
    complete = rewrite_mod.model_complete(owner, override_model=model, override_url=endpoint_url)

    async def _evaluate(version_id: str):
        return await evaluate_version(version_id, owner=owner)

    kwargs = {} if min_items is None else {"min_items": min_items}
    result = await rewrite_mod.run_cycle(complete, _evaluate, **kwargs)
    return result.as_dict()


async def run_research(owner: Optional[str] = None, *, focus: Optional[str] = None,
                       model: Optional[str] = None, endpoint_url: Optional[str] = None,
                       search=None, fetch=None) -> Dict[str, Any]:
    from src.selfimprove import research as research_mod

    if fetch is None and research_mod.get_options()["fetch_pages"]:
        fetch = research_mod.web_fetch()

    complete = rewrite_mod.model_complete(owner, max_tokens=3000, job="research",
                                          override_model=model, override_url=endpoint_url)
    result = await research_mod.run_research(complete, search or research_mod.web_search(),
                                             focus=focus, fetch=fetch)
    return result.as_dict()


async def run_deep_dive(owner: Optional[str] = None, *, focus: Optional[str] = None,
                        model: Optional[str] = None, endpoint_url: Optional[str] = None,
                        deep=None) -> Dict[str, Any]:
    from src.selfimprove import research as research_mod

    complete = rewrite_mod.model_complete(owner, max_tokens=3000, job="research",
                                          override_model=model, override_url=endpoint_url)
    result = await research_mod.run_deep_dive(complete, deep or research_mod.deep_researcher(owner),
                                              focus=focus)
    return result.as_dict()
