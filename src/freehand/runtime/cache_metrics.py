"""Compare consecutive trace records without printing prompts, tool results or routing keys."""
from __future__ import annotations

import json


def numbers(usage, pricing=None, long_above=272000):
    """Do not turn missing or inconsistent provider counters into evidence of a cache miss."""
    def count(n):
        return n if type(n) is int and n >= 0 else None

    u = usage if isinstance(usage, dict) else {}
    details = u.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    inp, out = count(u.get("input_tokens")), count(u.get("output_tokens"))
    read, write = count(details.get("cached_tokens")), count(details.get("cache_write_tokens"))
    valid = inp is not None and read is not None and read + (write or 0) <= inp
    if details.get("cache_write_tokens") is not None and write is None:
        valid = False
    fresh = inp - read if valid else None
    estimate = None
    if isinstance(pricing, dict) and valid and out is not None:
        above = pricing.get("long_above") or long_above
        rates = pricing
        if pricing.get("long") and type(above) in (int, float) and inp > above:
            rates = pricing["long"]
        if isinstance(rates, dict) and all(type(rates.get(k)) in (int, float)
                                           for k in ("input", "cached_input", "output")):
            base = rates["input"]
            wr = rates.get("cache_write", base)
            if type(wr) in (int, float) and (write is not None or wr == base):
                estimate = round((fresh - (write or 0)) * base + read * rates["cached_input"]
                                 + (write or 0) * wr + out * rates["output"], 10)
    charge = u.get("cost_usd")
    attr = u.get("attribution")
    fields = attr.get("request_fields") if isinstance(attr, dict) else None
    result = dict(input_tokens=inp, cached_tokens=read, fresh_tokens=fresh, cache_write_tokens=write,
                  output_tokens=out, estimated_cost_usd=estimate, usage_valid=valid if u else None,
                  reported_cost_usd=charge if type(charge) in (int, float) else None)
    for name in ("tools", "instructions"):
        part = fields.get(name) if isinstance(fields, dict) else None
        if isinstance(part, dict):
            for key in ("input_tokens", "cached_tokens"):
                result[f"{name}_{key}"] = count(part.get(key))
    return result


def common_input_bytes(reader, left, right, keep, lengths):
    """Common prefix of compact UTF-8 JSON input arrays, not tokens or a provider cache guarantee."""
    if left is None:
        return 0

    def compact(h):
        return json.dumps(reader.blobs[h], ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def size(h):
        if h not in lengths:
            lengths[h] = len(compact(h))
        return lengths[h]

    matched = 1 + max(0, keep - 1) + sum(size(h) for h in right[:keep])
    if keep == len(left) == len(right):
        return matched + 1
    if keep == min(len(left), len(right)):
        return matched
    a, b = compact(left[keep]), compact(right[keep])
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a.startswith(b[:mid]):
            lo = mid
        else:
            hi = mid - 1
    return matched + int(keep > 0) + lo


def rows(reader):
    """One row per attempted request, including failures and calls without an outcome yet."""
    previous, lengths, segments = {}, {}, {}
    for note in reader.notes:
        if note.get("kind") == "steer_usage":
            segments.setdefault(note["n"], []).append(numbers(note.get("usage")))
    failed = None
    edits = {e["turn"]: e["when"] for e in reader.edits}
    for n, req in reader.requests.items():
        reply = (reader.responses.get(n) or [{}])[-1]
        frame = reader.blobs[req["frame"]]
        reasoning = frame.get("reasoning")
        same = (req["frame"] == previous.get("frame") and req["key"] == previous.get("key")
                and req.get("cache_points") == previous.get("cache_points"))
        meta = dict(n=n, turn=req["turn"], lcp_items=req["keep"], previous_items=previous.get("items", 0),
                    input_items=req["items"], frame_unchanged=same if previous else None,
                    prefix_items=req["keep"] if same else 0, repeated_request=req["sha"] == previous.get("sha"),
                    previous_failed=failed, model=frame.get("model"),
                    effort=reasoning.get("effort") if isinstance(reasoning, dict) else None,
                    after_tool=any(isinstance(reader.blobs[h], dict) and
                                   reader.blobs[h].get("type") == "function_call_output" for h in req["add"]),
                    prior_edit=edits.get(req["turn"] - 1), **numbers(reply.get("usage")))
        recorded = reply.get("cache_metrics") or {}
        for key in ("transport", "ws_fallback", "resumed", "compaction", "after_compaction", "estimated_cost_usd"):
            meta[key] = recorded.get(key)
        if req["key"] == "input":
            left = previous.get("list") if previous.get("key") == "input" else None
            meta["lcp_input_bytes"] = common_input_bytes(reader, left, req["list"], req["keep"], lengths)
        meta.update(ok=reply.get("ok"), latency_s=reply.get("latency_s"), status=reply.get("status"))
        if n in segments:
            meta["earlier_steered_segments"] = segments[n]
        yield meta
        previous, failed = req, reply.get("ok") is False
