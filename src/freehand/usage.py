"""Usage from recorded counters only; no provider requests or transcript content."""
from __future__ import annotations

from typing import Any


def _pct(n, d):
    return round(100 * n / d, 2) if d else None


def report(m: dict, cfg: dict, est: int | None = None) -> dict[str, Any]:
    i, o = m.get("input_tokens", 0), m.get("output_tokens", 0)
    r, w = m.get("cached_tokens", 0), m.get("cache_write_tokens", 0)
    n = m.get("model_calls", 0)
    t = m.get("model_latency_s", 0)
    e = est if est is not None else m.get("last_context_tokens", 0)
    c = cfg.get("context_window") or None
    h = {k: v for k, v in (m.get("usage_details") or {}).items() if type(v) in (float, int)}
    raw = m.get("last_usage") or {}
    l = {k: raw[k] for k in ("input_tokens", "cached_tokens", "cache_write_tokens", "output_tokens",
                              "reasoning_tokens", "cost_usd", "compaction", "service_tier", "speed", "provider",
                              "cost_source") if k in raw}
    a = m.get("reasoning_tokens", 0)
    return dict(model=cfg.get("model"), provider=cfg.get("provider") or l.get("provider"),
                calls=n, input_tokens=i, fresh_tokens=max(0, i - r - w), cached_tokens=r, cache_write_tokens=w,
                cache_read_percent=_pct(r, i), output_tokens=o, reasoning_tokens=a, other_output_tokens=max(0, o - a),
                total_tokens=i + o, context_tokens=e, context_estimated=est is not None, context_window=c,
                context_percent=_pct(e, c), context_remaining=max(0, c - e) if c else None,
                mean_input_tokens=round(i / n, 1) if n else None, latency_s=t,
                mean_latency_s=round(t / n, 2) if n else None, output_per_second=round(o / t, 1) if t else None,
                cost_usd=m.get("cost_usd") if m.get("cost_known", True) and n else None,
                cost_basis="FreeHand log: reported or API estimate, not a subscription bill",
                activity={k: m[k] for k in ("tool_calls", "bash_calls", "images", "patches", "transcript_edits",
                                             "throttle_waits", "throttle_wait_s") if k in m},
                usage_details=h, last_request=l or None, detail_calls=h.get("requests", 0))


def lines(d: dict):
    n, h, l = d["calls"], d["usage_details"], d["last_request"]
    yield (f"This session: {n:,} model call{'s' if n != 1 else ''} · {d['total_tokens']:,} tokens · "
           f"{d['provider'] or 'Freehand'} · {d['model']}")
    c, e = d["context_window"], d["context_tokens"]
    ctx = f"Context {'~' if d['context_estimated'] else ''}{e:,}"
    yield ctx + (f" / {c:,} ({d['context_percent']:g}%) · {d['context_remaining']:,} free"
                 if c else " · window unknown")
    p = d["cache_read_percent"]
    yield (f"Input {d['input_tokens']:,} · fresh {d['fresh_tokens']:,} · cache read {d['cached_tokens']:,}"
           + (f" ({p:g}%)" if p is not None else "") + f" · write {d['cache_write_tokens']:,}")
    if d["cache_write_tokens"]:
        a, b = (h.get(f"ephemeral_{k}_input_tokens", 0) for k in ("5m", "1h"))
        yield f"Writes: 5m {a:,} · 1h {b:,} · unspecified {max(0, d['cache_write_tokens'] - a - b):,}"
    yield (f"Output {d['output_tokens']:,} · reported reasoning {d['reasoning_tokens']:,} · "
           f"other or unsplit {d['other_output_tokens']:,}")
    if n:
        yield (f"Mean input {d['mean_input_tokens']:,} · model time {d['latency_s']:,}s · "
               f"mean {d['mean_latency_s']}s" + (f" · {d['output_per_second']} output/s" if d['latency_s'] else ""))
    if l and "input_tokens" in l:
        tier = " · ".join(l[k] for k in ("service_tier", "speed") if l.get(k))
        yield ("Last " + ("compaction" if l.get("compaction") else "request") + (" · " + tier if tier else "")
               + f": {l['input_tokens']:,} in · {l['cached_tokens']:,} read · {l['cache_write_tokens']:,} written · "
               f"{l['output_tokens']:,} out · {l['reasoning_tokens']:,} reasoning")
    if h.get("requests"):
        yield (f"Detail: {h['requests']:,}/{n:,} calls · peak input {h['peak_input']:,} · "
               f"{h['cache_hits']:,} cache hits ({_pct(h['cache_hits'], h['requests']):g}%)")
        if h.get("compactions"):
            yield (f"Included: {h['compactions']:,} compactions · {h['compaction_input']:,} in · "
                   f"{h['compaction_output']:,} out")
        for k, v in sorted(h.items()):
            if (k.endswith(("_tokens", "_requests")) and not k.startswith("ephemeral_")
                    or k in ("iterations", "standard_calls", "fast_calls")):
                yield f"{k.replace('_', ' ').capitalize()}: {v:,}"
    a = d["activity"]
    if a.get("tool_calls") or a.get("images"):
        yield (f"Tools {a.get('tool_calls', 0):,} · shell {a.get('bash_calls', 0):,} · "
               f"images {a.get('images', 0):,} · patches {a.get('patches', 0):,}")
    if a.get("throttle_waits"):
        yield f"Rate-limit waits {a['throttle_waits']:,} · {a.get('throttle_wait_s', 0):,}s"
    if n:
        x = d["cost_usd"]
        yield (f"Logged USD ${x:.6f}" if x is not None else "Total cost unavailable") + " · not a subscription bill"
        for k in ("reported", "estimated", "unpriced"):
            if h.get(k + "_calls"):
                v = h.get(k + "_usd")
                yield f"{k.capitalize()} · {h[k + '_calls']:,} calls" + (f" · ${v:.6f}" if v is not None else "")
        if n > d["detail_calls"]:
            yield "Earlier calls lack provider detail. Only recorded fields are counted."


def live(m: dict, cfg: dict, width: int, fmt, est: int | None = None) -> str:
    # No scanning or pricing in the redraw path; the counters advance after each metered response.
    e = est if est is not None else m.get("last_context_tokens", 0)
    c = cfg.get("context_window")
    i, o, r = (m.get(k, 0) for k in ("input_tokens", "output_tokens", "cached_tokens"))
    p = f"{round(100 * e / c)}%" if c else ""
    ctx = ("~" if est is not None else "") + fmt(e) + (f"/{fmt(c)} {p}" if c else "")
    s = f"ctx {ctx} · {fmt(i + o)} tokens"
    if len(s) > width:
        return f"ctx {p or fmt(e)} · {fmt(i + o)} tok"[:width]
    for v in (f"{fmt(i)} in · {fmt(o)} out", f"{100 * r / i:.0f}% read" if i else "",
              f"{fmt(m.get('reasoning_tokens', 0))} reasoning", f"{m.get('model_calls', 0)} calls",
              f"~${m.get('cost_usd', 0):.4f}" if m.get("cost_known", True) and i else ""):
        if v and len(s) + 3 + len(v) <= width:
            s += " · " + v
    return s
