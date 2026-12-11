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
from typing import Any, Dict, Optional
from urllib.parse import urlparse

SETTING_KEY = "bg_model"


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


def get_config() -> Dict[str, Any]:
    """The effective background model, and where it came from."""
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


def overrides() -> Dict[str, str]:
    cfg = get_config()
    if cfg["source"] == "default":
        return {}
    return {"override_url": cfg["endpoint_url"], "override_model": cfg["model"]}


async def test_connection(endpoint_url: Optional[str] = None, model: Optional[str] = None,
                          owner: Optional[str] = None, timeout: float = 120) -> Dict[str, Any]:
    """Send one tiny prompt to exactly this endpoint (no fallback) and time it."""
    from src.llm_core import llm_call_async_with_fallback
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
