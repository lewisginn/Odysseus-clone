"""Pull one JSON object out of a chatty model reply."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable

_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


def extract_object(reply: Any, required: Iterable[str] = ()) -> Dict[str, Any]:
    """Return the first JSON object in ``reply`` that has every ``required`` key.

    Models wrap JSON in prose, fences and <think> blocks, and often mention
    braces after it ("fill in {name}"), so a greedy ``{.*}`` match breaks.
    This tries a decode at each ``{`` instead and keeps the first object that
    parses (and carries the required keys).
    """
    text = _THINK_RE.sub("", str(reply or ""))
    need = tuple(required)
    decoder = json.JSONDecoder()
    first_error = None
    found_object = False
    i = text.find("{")
    while i != -1:
        try:
            data, _end = decoder.raw_decode(text, i)
        except json.JSONDecodeError as exc:
            first_error = first_error or exc
        else:
            if isinstance(data, dict):
                found_object = True
                if all(k in data for k in need):
                    return data
        i = text.find("{", i + 1)
    if found_object and need:
        raise ValueError(f"model reply JSON lacks {', '.join(repr(k) for k in need)}")
    if first_error is not None:
        raise ValueError(f"model reply JSON did not parse: {first_error.msg}")
    raise ValueError("model reply contained no JSON object")
