"""Server-reported model limits; no catalog guesses or persistent manual overrides."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse


def context_window(row: Any) -> int | None:
    if not isinstance(row, dict):
        return None
    candidates = [row.get(k) for k in ("context_window", "context_length", "max_model_len", "input_token_limit")]
    for key in ("top_provider", "meta"):
        nested = row.get(key)
        if isinstance(nested, dict):
            candidates.append(nested.get("context_length"))
    return next((v for v in candidates if type(v) is int and 0 < v <= 100_000_000), None)


def refresh_local(config: dict[str, Any], fetch: Any) -> None:
    """Refresh only local Chat servers, between turns. Explicit user limits always win.

    This is in-memory: discovery must never turn a server fact into a manual limit in config.json.
    A failed discovery leaves the previous limit usable; no inference is sent here.
    """
    base = str(config.get("api_base") or "").rstrip("/")
    if config.get("provider") != "openai-chat" or config.get("gateway"):
        return
    if urlparse(base).hostname not in ("localhost", "127.0.0.1", "::1"):
        return
    defaults = config.get("model_defaults")
    if isinstance(defaults, dict):
        manual = defaults.get("context_window")
    else:
        manual = config.get("context_window")
        previous = config.get("_local_context_discovery")
        if previous == (base, config.get("model"), manual):
            manual = None
    options = config.get("model_options") or {}
    if manual or (options.get(config.get("model")) or {}).get("context_window"):
        return
    try:
        data = fetch(base + "/models")
        for row in data.get("data") or data.get("models") or []:
            if isinstance(row, dict) and (row.get("id") or row.get("slug")) == config.get("model"):
                window = context_window(row)
                if window:
                    config["context_window"] = window
                    config["_local_context_discovery"] = (base, config.get("model"), window)
                break
    except (OSError, ValueError, TypeError, AttributeError):
        pass
