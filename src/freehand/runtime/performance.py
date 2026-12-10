"""Human-facing last-call metrics. Server compute rates are distinct from request throughput."""
from __future__ import annotations

import math
from typing import Any


def positive(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def metrics(response: dict[str, Any]) -> dict[str, Any]:
    timings = response.get("timings")
    timings = timings if isinstance(timings, dict) else {}
    result: dict[str, Any] = {}
    for name, count, duration, rate in (
        ("generation", "predicted_n", "predicted_ms", "predicted_per_second"),
        ("prefill", "prompt_n", "prompt_ms", "prompt_per_second"),
    ):
        value = positive(timings.get(rate))
        n, ms = positive(timings.get(count)), positive(timings.get(duration))
        if name == "prefill" and n:
            cached = timings.get("cached_n", 0)
            if type(cached) not in (int, float) or not math.isfinite(cached) or cached < 0:
                n = None
            else:
                n = max(0, n - cached)
        if value is None and n and ms:
            value = n * 1000 / ms
        if value:
            result[name + "_tps"] = value
    latency = positive(response.get("_latency_s"))
    tokens = positive((response.get("usage") or {}).get("output_tokens"))
    if latency and tokens:
        result["request_tps"] = tokens / latency
    return result
