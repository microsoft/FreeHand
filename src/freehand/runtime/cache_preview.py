"""Local what-if estimates for transcript edits. No API calls, historical messages or billing changes."""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING
from typing import Any, Callable

if __package__:
    from . import compaction, providers
else:  # standalone runtime
    import compaction
    import providers


def _input(cfg: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Compare snapshot references in place; loading or capturing an image is not part of a preview.
    if cfg.get("provider") == providers.RESPONSES:
        return providers.Responses.input_items(items, cfg.get("reasoning_effort") == "persistent")
    if cfg.get("provider") == providers.CHAT:
        return providers.Chat.input_items(cfg, items)
    if cfg.get("provider") == providers.ANTHROPIC:
        return providers.Anthropic.joined_results(providers.Anthropic.sendable(items))
    return items


def _prefix(old: list, new: list) -> int:
    """Stop at the first difference, even when later items match. Credit a shared start within a text block."""
    weight = 0
    for a, b in zip(old, new):
        if a == b:
            weight += compaction.estimate(a)
            continue
        if not isinstance(a, dict) or not isinstance(b, dict):
            break
        for key in ("output", "content", "text"):
            left, right = a.get(key), b.get(key)
            if key not in a or {**a, key: right} != b:
                continue
            if isinstance(left, str) and isinstance(right, str):
                end = next((i for i, (x, y) in enumerate(zip(left, right)) if x != y), min(len(left), len(right)))
                weight += end // 4
            elif isinstance(left, list) and isinstance(right, list):
                # Per-part rounding may add up to more than the weight of the whole message.
                weight += min(_prefix(left, right), compaction.estimate(a), compaction.estimate(b))
            break
        break
    return weight


def _costs(n: int, m: int, warm: int, kept: int, old: dict, new: dict, writes: bool) -> dict[str, Any] | None:
    """The next input under either choice, then equally warm, constant-size inputs until the edit pays off."""
    def prices(rate: dict) -> tuple[Decimal, Decimal]:
        # Rates originate as per-million prices divided by 1e6. Don't let float noise add a whole payback turn.
        def price(key: str) -> Decimal:
            return Decimal(format(float(rate[key]), '.12g'))
        return price("cached_input"), price("cache_write" if writes and "cache_write" in rate else "input")

    if not all("cached_input" in rate and "input" in rate for rate in (old, new)):
        return None
    read0, miss0 = prices(old)
    read1, miss1 = prices(new)
    if not all(price.is_finite() and price >= 0 for price in (read0, miss0, read1, miss1)):
        return None
    keep = warm * read0 + (n - warm) * miss0
    edit = kept * read1 + (m - kept) * miss1
    saved = keep - edit
    recurring = n * read0 - m * read1
    extra = None
    if saved >= 0:
        extra = 0
    elif recurring > 0:
        extra = int((-saved / recurring).to_integral_value(rounding=ROUND_CEILING))
    return {"keep_usd": float(keep), "edit_usd": float(edit), "savings_usd": float(saved),
            "savings_pct": float(saved * 100 / keep) if keep else None, "additional_calls": extra}


def preview(cfg: dict[str, Any], meta: dict[str, Any], before: list[dict[str, Any]], draft: list[dict[str, Any]],
            rates: Callable[..., dict]) -> dict[str, Any] | None:
    """Check an on-disk proposal. Only the unfinished part of the active batch can still receive results."""
    count = (meta.get("cache_baseline") or {}).get("items", len(before))
    tail = before[count:] if meta.get("status") == "running" else []
    merged = compaction.checked_edit(draft, tail, cfg)
    return estimate(cfg, meta, before, merged, rates)


def estimate(cfg: dict[str, Any], meta: dict[str, Any], before: list[dict[str, Any]], draft: list[dict[str, Any]],
             rates: Callable[..., dict], *, mid_turn: bool = False) -> dict[str, Any] | None:
    """Estimate both *next* inputs. Only the last submitted input is assumed warm, never the tool calls just saved."""
    tokens = providers.count(meta.get("last_context_tokens"))
    baseline = meta.get("cache_baseline") or {}
    if tokens <= 0 or meta.get("transcript_edit_pending") or cfg.get("provider") == providers.COPILOT:
        return None
    if not isinstance(baseline, dict) or (baseline and any(baseline.get(k) != cfg.get(k)
                                                           for k in ("provider", "model"))):
        return None
    # Sessions saved by an older Freehand have a token count but no boundary or prompt size.
    count, fixed = baseline.get("items", len(before)), baseline.get("fixed", 0)
    if type(count) is not int or not 0 <= count <= len(before) or type(fixed) is not int or fixed < 0:
        return None
    # The runtime puts any missing current-turn items back. Don't credit a draft for dropping them.
    tail = before[count:]
    if mid_turn and tail:
        draft = compaction.with_tail(draft, tail)
    old, new = _input(cfg, before[:count]), _input(cfg, draft)
    # Calibrate the local character/image weights to the service's reported input, including prompt and tools.
    size = fixed + sum(map(compaction.estimate, old))
    if not size:
        return None

    def compare(candidate: list[dict[str, Any]]) -> tuple[int, int]:
        # Chat's reasoning policy can depend on the entire history, not on the new items alone.
        total = round(tokens * (fixed + sum(map(compaction.estimate, candidate))) / size)
        warm = round(tokens * (fixed + _prefix(old, candidate)) / size)
        return total, warm

    n, warm = compare(_input(cfg, before)) if tail else (tokens, tokens)
    m, kept = compare(new)
    writes = cfg.get("provider") == providers.ANTHROPIC or bool(baseline.get("writes"))
    try:
        prices = _costs(n, m, warm, kept, rates(cfg, n), rates(cfg, m), writes)
    except (ValueError, TypeError, ArithmeticError, AttributeError):
        # A missing or malformed price for a different context tier must not prevent a transcript edit.
        prices = None
    return {"tokens_before": n, "tokens_after": m, "prefix_tokens": kept, "uncached_tokens": m - kept,
            "uncached_before": n - warm, "cost": prices}
