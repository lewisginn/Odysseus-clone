"""Background-worker model and host (milestone 7).

Evals, rewrites, research and the queue all run on the "background model". By
default that is upstream's background-task chain (the utility model, then the
default chat model). It can be pointed somewhere else, for example a lighter
7-8B model on a second machine, without touching the chat model:

* Self-Improve -> Settings in the UI (stored in the fork's settings table), or
* ``ODYSSEUS_BG_ENDPOINT`` + ``ODYSSEUS_BG_MODEL`` in the environment.

The UI setting wins over the environment. Both a URL and a model are needed;
half a setting is ignored. If the background host is down, calls fall back to
the normal chain, so a sleeping second machine slows things down but never
blocks them. There is no default model: nothing here picks one for you.
"""

from __future__ import annotations

import os
import time
from typing import Any, Awaitable, Dict, Optional, TypeVar
from urllib.parse import urlparse

T = TypeVar("T")

SETTING_KEY = "bg_model"
JOBS_KEY = "bg_model_jobs"
HEALTH_KEY = "bg_model_health"
CALLS_KEY = "bg_model_calls"   # last real call per job: {job: {ok, error, at}}

# Background jobs that can each get their own model. Unset jobs use the
# background model above, then upstream's chain. "implement" writes code for
# approved queue items, so it is the one most worth pointing at a stronger model.
JOBS = {
    "rewrite": "Instruction rewrites",
    "evals": "Evals (answers and judge)",
    "research": "Background research",
    "implement": "Queue implementer",
}


class BgModelError(ValueError):
    pass


def _store():
    from src.selfimprove.proposals import get_proposal_store
    return get_proposal_store()


def validate(endpoint_url: str, model: str) -> Dict[str, str]:
    url = (endpoint_url or "").strip().rstrip("/")
    model = (model or "").strip()
    if not url and not model:
        return {"endpoint_url": "", "model": ""}
    if not url or not model:
        raise BgModelError("set both an endpoint URL and a model, or clear both")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BgModelError("the endpoint must be an http(s) URL, e.g. http://192.168.1.50:11434/v1")
    if parsed.username or parsed.password:
        raise BgModelError("put credentials in the endpoint's settings, not in the URL")
    if len(url) > 500 or len(model) > 200:
        raise BgModelError("endpoint URL or model name is too long")
    return {"endpoint_url": url, "model": model}


def _check_job(job: Optional[str]) -> Optional[str]:
    if job is not None and job not in JOBS:
        raise BgModelError(f"unknown job {job!r}; expected one of {', '.join(JOBS)}")
    return job


def _job_settings() -> Dict[str, Dict[str, str]]:
    try:
        saved = _store().get_setting(JOBS_KEY) or {}
    except Exception:
        saved = {}
    return {k: v for k, v in saved.items()
            if k in JOBS and isinstance(v, dict) and v.get("endpoint_url") and v.get("model")}


def get_config(job: Optional[str] = None) -> Dict[str, Any]:
    """The effective model for ``job`` (or the shared background model), and its source."""
    if _check_job(job):
        own = _job_settings().get(job)
        if own:
            return {"endpoint_url": own["endpoint_url"], "model": own["model"], "source": "job"}
    try:
        saved = _store().get_setting(SETTING_KEY) or {}
    except Exception:
        saved = {}
    if saved.get("endpoint_url") and saved.get("model"):
        return {"endpoint_url": saved["endpoint_url"], "model": saved["model"], "source": "settings"}
    url = (os.getenv("ODYSSEUS_BG_ENDPOINT") or "").strip()
    model = (os.getenv("ODYSSEUS_BG_MODEL") or "").strip()
    if url and model:
        return {"endpoint_url": url, "model": model, "source": "env"}
    return {"endpoint_url": "", "model": "", "source": "default",
            "partial_env": bool(url) != bool(model)}


def set_config(endpoint_url: str, model: str) -> Dict[str, Any]:
    value = validate(endpoint_url, model)
    _store().set_setting(SETTING_KEY, value if value["endpoint_url"] else None)
    from src.selfimprove import activity
    activity.log("settings.bg_model",
                 f"Background model set to {value['model']} at {value['endpoint_url']}"
                 if value["endpoint_url"] else "Background model cleared (uses the default chain)")
    return get_config()


def set_job_config(job: str, endpoint_url: str, model: str) -> Dict[str, Any]:
    """Give one job its own model; blank values clear it back to the shared one."""
    _check_job(job)
    value = validate(endpoint_url, model)
    jobs = _job_settings()
    if value["endpoint_url"]:
        jobs[job] = value
    else:
        jobs.pop(job, None)
    _store().set_setting(JOBS_KEY, jobs or None)
    from src.selfimprove import activity
    activity.log("settings.bg_model",
                 f"{JOBS[job]} now use {value['model']} at {value['endpoint_url']}"
                 if value["endpoint_url"] else f"{JOBS[job]} use the background model again")
    return get_config(job)


def all_config() -> Dict[str, Any]:
    calls = last_calls()
    return {"bg_model": get_config(),
            "jobs": {job: {"label": label, **get_config(job), "last_call": calls.get(job)}
                     for job, label in JOBS.items()},
            "health": get_health()}


def last_calls() -> Dict[str, Dict[str, Any]]:
    try:
        value = _store().get_setting(CALLS_KEY)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def record_call(job: str, ok: bool, error: str = "") -> None:
    """Remember how a job's last real model call went.

    This is the job's outcome, not one model's health: the background chain
    may have fallen back to another endpoint, so a success says the job got
    an answer, and a failure says every candidate failed.
    """
    if job not in JOBS:
        return
    try:
        calls = last_calls()
        calls[job] = {"ok": bool(ok), "error": str(error or "")[:300], "at": int(time.time())}
        _store().set_setting(CALLS_KEY, calls)
    except Exception:
        pass


async def tracked(job: str, call: Awaitable[T]) -> T:
    """Await a background model call and record its outcome for ``job``."""
    try:
        result = await call
    except Exception as exc:
        record_call(job, False, getattr(exc, "detail", None) or str(exc) or type(exc).__name__)
        raise
    record_call(job, True)
    return result


def get_health() -> Optional[Dict[str, Any]]:
    """The last connection test of the shared background model, if it still applies."""
    try:
        last = _store().get_setting(HEALTH_KEY)
    except Exception:
        return None
    if not isinstance(last, dict):
        return None
    cfg = get_config()
    # A result for an endpoint that is no longer configured is just noise.
    last = dict(last)
    last["stale"] = (last.get("endpoint_url"), last.get("model")) != (cfg["endpoint_url"], cfg["model"])
    return last


def _record_health(result: Dict[str, Any], endpoint_url: str, model: str) -> None:
    try:
        _store().set_setting(HEALTH_KEY, {
            "ok": bool(result.get("ok")), "seconds": result.get("seconds"),
            "error": (result.get("error") or "")[:300], "endpoint_url": endpoint_url,
            "model": model, "at": int(time.time())})
    except Exception:
        pass


def overrides(job: Optional[str] = None) -> Dict[str, str]:
    cfg = get_config(job)
    if cfg["source"] == "default":
        return {}
    return {"override_url": cfg["endpoint_url"], "override_model": cfg["model"]}


async def test_connection(endpoint_url: Optional[str] = None, model: Optional[str] = None,
                          owner: Optional[str] = None, timeout: float = 120) -> Dict[str, Any]:
    """Send one tiny prompt to exactly this endpoint (no fallback) and time it.

    The result of testing the saved background model is kept as its health.
    """
    from src.task_endpoint import resolve_task_candidates

    if endpoint_url is None and model is None:
        cfg = get_config()
        endpoint_url, model = cfg["endpoint_url"], cfg["model"]
    value = validate(endpoint_url or "", model or "")
    if not value["endpoint_url"]:
        return {"ok": False, "error": "no background model set; the default chain is used"}
    headers = {}
    for url, m, h in resolve_task_candidates(override_url=value["endpoint_url"],
                                             override_model=value["model"], owner=owner):
        if url == value["endpoint_url"] and m == value["model"]:
            headers = h
            break
    started = time.monotonic()
    result = await _probe(value, headers, timeout, started)
    cfg = get_config()
    if (cfg["endpoint_url"], cfg["model"]) == (value["endpoint_url"], value["model"]):
        _record_health(result, value["endpoint_url"], value["model"])
    return result


async def _probe(value: Dict[str, str], headers: Dict[str, str], timeout: float,
                 started: float) -> Dict[str, Any]:
    from src.llm_core import llm_call_async_with_fallback
    try:
        reply = await llm_call_async_with_fallback(
            [(value["endpoint_url"], value["model"], headers)],
            messages=[{"role": "user", "content": "Reply with the single word OK."}],
            temperature=0, max_tokens=16, timeout=timeout, max_retries=0)
    except Exception as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        return {"ok": False, "error": str(detail)[:500],
                "seconds": round(time.monotonic() - started, 2)}
    return {"ok": True, "reply": str(reply).strip()[:200],
            "seconds": round(time.monotonic() - started, 2), **value}
