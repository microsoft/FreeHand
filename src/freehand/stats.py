"""Token use over a period: Freehand sessions, and for comparison Codex and Claude Code from their local logs.

Codex: ~/.codex/sessions/**/rollout-*.jsonl, the last `token_count` event of each rollout (cumulative usage; input
includes cached). Claude Code: ~/.claude/projects/*/*.jsonl, assistant entries' `message.usage`, deduplicated by
message ID and request ID (input excludes cache reads and writes, which are added here). Costs are estimates at API
prices from the runtime's price table; models without a price are counted but not priced.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from freehand import session
from freehand.runtime.agent import PRICING, base_model, cached_pricing, peak_active


@dataclass
class Totals:
    sessions: set[str] = field(default_factory=set)
    calls: int = 0
    input: int = 0          # all input tokens, cached included
    cached: int = 0
    written: int = 0
    output: int = 0
    cost: float = 0.0
    unpriced: int = 0       # input tokens of models without a price

    def add(self, sid: str, model: str | None, calls: int, inp: int, cached: int, written: int, out: int,
            cost: float | None = None) -> None:
        self.sessions.add(sid)
        self.calls += calls
        self.input += inp
        self.cached += cached
        self.written += written
        self.output += out
        if cost is None:
            cost = estimate(model, inp, cached, written, out)
        if cost is None:
            self.unpriced += inp
        else:
            self.cost += cost


def session_cost(meta: dict[str, Any], model: str | None, path: Path | None = None) -> tuple[float, bool]:
    """The cost a session recorded, or an estimate from its tokens (or its journal) when it gained a price since."""
    if meta.get("cost_known", True):
        return float(meta.get("cost_usd") or 0), True
    if path is not None and pricing_for(model) is not None:
        found = journal_cost(path, model)
        if found is not None and found[1]:
            return found
    estimated = estimate(model, int(meta.get("input_tokens") or 0), int(meta.get("cached_tokens") or 0),
                         int(meta.get("cache_write_tokens") or 0), int(meta.get("output_tokens") or 0))
    return (round(estimated, 6), True) if estimated is not None else (0.0, False)


def journal_cost(path: Path, model: str | None) -> tuple[float, bool] | None:
    """Price a session's recorded model calls from the journal, at the rate in force when each was made."""
    from freehand import export                 # here, not at the top: export loads the whole session reader

    total, complete, calls = 0.0, True, 0
    for ev in export.journal(path):
        if ev.get("kind") != "model_call":
            continue
        calls += 1
        recorded = ev.get("cost_usd")
        if isinstance(recorded, (int, float)):
            total += float(recorded)
            continue
        at = ev.get("started_at") or ev.get("ts")
        value = estimate_at(ev.get("request_model") or ev.get("model") or model,
                            int(ev.get("input_tokens") or 0), int(ev.get("cached_tokens") or 0),
                            int(ev.get("cache_write_tokens") or 0), int(ev.get("output_tokens") or 0),
                            float(at) if isinstance(at, (int, float)) else None)
        if value is None:
            complete = False
        else:
            total += value
    return (round(total, 6), complete) if calls else None


def pricing_for(model: str | None, at: float | None = None) -> dict[str, Any] | None:
    """The rates for *model* at *at*: the peak table of its schedule when that moment is in a peak window."""
    name = str(model or "")
    pr = PRICING.get(name) or PRICING.get(base_model(name)) or cached_pricing(name)
    schedule = str(pr.get("peak_schedule") or "") if isinstance(pr, dict) else ""
    if isinstance(pr, dict) and pr.get("peak") and schedule and at is not None and peak_active(schedule, at):
        return pr["peak"]
    return pr


def estimate(model: str | None, inp: int, cached: int, written: int, out: int) -> float | None:
    return estimate_at(model, inp, cached, written, out)


def estimate_at(model: str | None, inp: int, cached: int, written: int, out: int,
                at: float | None = None) -> float | None:
    pr = pricing_for(model, at)
    if not pr:
        return None
    plain = max(inp - cached - written, 0)
    return (plain * pr["input"] + cached * pr["cached_input"] + written * pr.get("cache_write", pr["input"])
            + out * pr["output"])


def _lines(path: Path) -> Iterable[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def freehand(since: float, by: dict[str, Totals]) -> None:
    for s in session.all_sessions():
        if s["updated"] < since:
            continue
        m = s.get("meta") or {}
        try:
            model = json.loads((s["path"] / "config.json").read_text(encoding="utf-8")).get("model")
        except (OSError, ValueError):
            model = None
        cost, known = session_cost(m, model, s["path"])
        by.setdefault(f"Freehand|{model}", Totals()).add(
            s["id"], model, int(m.get("model_calls") or 0), int(m.get("input_tokens") or 0),
            int(m.get("cached_tokens") or 0), int(m.get("cache_write_tokens") or 0), int(m.get("output_tokens") or 0),
            cost if known else None)


def codex(since: float, by: dict[str, Totals], root: Path | None = None) -> None:
    root = root or Path.home() / ".codex" / "sessions"
    for path in root.glob("**/rollout-*.jsonl") if root.is_dir() else []:
        if path.stat().st_mtime < since:
            continue
        model, total, calls = None, None, 0
        for ev in _lines(path):
            payload = ev.get("payload") or {}
            if ev.get("type") == "turn_context" and payload.get("model"):
                model = payload["model"]
            elif ev.get("type") == "event_msg" and payload.get("type") == "token_count" and payload.get("info"):
                calls += 1
                total = payload["info"].get("total_token_usage") or total
        if total:
            by.setdefault(f"Codex|{model}", Totals()).add(
                path.stem, model, calls, int(total.get("input_tokens") or 0), int(total.get("cached_input_tokens") or 0),
                int(total.get("cache_write_input_tokens") or 0), int(total.get("output_tokens") or 0))


def claude_code(since: float, by: dict[str, Totals], root: Path | None = None) -> None:
    root = root or Path.home() / ".claude" / "projects"
    for path in root.glob("*/*.jsonl") if root.is_dir() else []:
        if path.stat().st_mtime < since:
            continue
        seen: set[tuple[Any, Any]] = set()
        for ev in _lines(path):
            msg = ev.get("message") or {}
            u = msg.get("usage")
            if ev.get("type") != "assistant" or not u:
                continue
            key = (msg.get("id"), ev.get("requestId"))
            if key in seen:
                continue
            seen.add(key)
            read, written = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
            model = msg.get("model")
            by.setdefault(f"Claude Code|{model}", Totals()).add(
                path.stem, model, 1, int(u.get("input_tokens") or 0) + read + written, read, written,
                int(u.get("output_tokens") or 0))


def collect(days: float) -> dict[str, Totals]:
    since = time.time() - days * 86400
    by: dict[str, Totals] = {}
    freehand(since, by)
    codex(since, by)
    claude_code(since, by)
    return by


def report(by: dict[str, Totals], by_model: bool) -> list[str]:
    groups: dict[str, Totals] = {}
    for key, t in by.items():
        tool, model = key.split("|", 1)
        name = f"{tool} · {model}" if by_model else tool
        g = groups.setdefault(name, Totals())
        g.sessions |= t.sessions
        for f in ("calls", "input", "cached", "written", "output", "cost", "unpriced"):
            setattr(g, f, getattr(g, f) + getattr(t, f))
    width = max([len(n) for n in groups] + [8])
    rows = [f"{'':{width}}  sessions   calls     input  cached    output  est. cost at API prices"]
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1].input):
        cached = f"{100 * g.cached / g.input:.0f}%" if g.input else "-"
        cost = f"${g.cost:,.2f}" + (" + unpriced" if g.unpriced else "")
        rows.append(f"{name:{width}}  {len(g.sessions):>8}  {g.calls:>6}  {g.input / 1e6:>7.2f}M  {cached:>6}  "
                    f"{g.output / 1e6:>7.3f}M  {cost}")
    return rows
