"""Read local usage counters without printing conversations, paths or provider configuration."""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from freehand import session, stats, usage
from freehand.runtime import agent


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _model(name):
    return name if isinstance(name, str) and re.fullmatch(r"[\w./:@+-]{1,120}", name) else "unknown"


def _provider(source, model, api):
    name = agent.base_model(model).lower()
    if name.startswith("claude-") or api == "anthropic":
        return "anthropic"
    if name.startswith(("gpt-", "o1", "o3", "o4", "codex-")) or api in ("openai-chat", "openai-responses"):
        return "openai"
    return {"codex": "openai", "claude": "anthropic"}.get(source, "other")


@lru_cache(maxsize=128)
def _rates(model):
    return agent.PRICING.get(agent.base_model(model)) or agent.cached_pricing(model)


def _tokens(u, source):
    extra = u.get("usage_details") or {}
    inp, out = _count(u.get("input_tokens")), _count(u.get("output_tokens"))
    if source == "claude":
        read = _count(u.get("cache_read_input_tokens"))
        c = u.get("cache_creation") or {}
        written = _count(u.get("cache_creation_input_tokens")) or sum(
            _count(c.get(k)) for k in ("ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"))
        inp += read + written
    else:
        read = _count(u.get("cached_tokens", u.get("cached_input_tokens")))
        written = _count(u.get("cache_write_tokens", u.get("cache_write_input_tokens")))
    thinking = _count(u.get("reasoning_tokens", u.get("reasoning_output_tokens"))) or _count(
        (u.get("output_tokens_details") or {}).get("thinking_tokens"))
    if read + written > inp or thinking > out:
        raise ValueError("inconsistent counters")
    counts = Counter(input_tokens=inp, output_tokens=out, cached_tokens=read,
                     cache_write_tokens=written, reasoning_tokens=thinking)
    details = agent._usage_detail(u)
    if source == "freehand":
        # Only numeric subcounts from the same allowlist we use for new provider records.
        details.update({k: _count(v) for k, v in extra.items() if k in agent.USAGE_FIELDS})
    if isinstance(u.get("iterations"), list):
        details["iterations"] = len(u["iterations"])
    if u.get("kind") == "cache_keepalive":
        details["cache_keepalives"] = 1
    if u.get("purpose") == "compaction":
        details.update(compactions=1, compaction_input=inp, compaction_output=out)
    for key in ("service_tier", "speed"):
        if u.get(key) in ("auto", "default", "standard", "priority", "fast", "flex", "batch", "scale"):
            details[key + "_" + u[key]] = 1
    latency = u.get("latency_s")
    if type(latency) in (float, int) and math.isfinite(latency) and latency >= 0:
        details["latency_s"] = latency
    return counts, details


@dataclass
class Totals:
    sessions: set = field(default_factory=set)
    tokens: Counter = field(default_factory=Counter)
    details: Counter = field(default_factory=Counter)
    peak: int = 0
    cost: float = 0
    missing: int = 0

    def add(self, sid, counts, details, cost, kind, aggregate):
        self.sessions.add(sid)
        self.tokens.update(counts)
        self.details.update(details)
        if aggregate:
            self.details["aggregate_records"] += 1
        else:
            self.details["requests"] += 1
            self.details["request_input"] += counts["input_tokens"]
            self.details["cache_hits"] += int(counts["cached_tokens"] > 0)
            self.peak = max(self.peak, counts["input_tokens"])
        if cost is None:
            self.missing += 1
        else:
            self.cost += cost
            self.details[kind + "_usd"] += cost

    def report(self):
        n = self.details["requests"]
        d = usage.report(dict(self.tokens, model_calls=n), {})
        keys = ("input_tokens", "cached_tokens", "fresh_tokens", "cache_write_tokens", "cache_read_percent",
                "output_tokens", "reasoning_tokens", "other_output_tokens", "total_tokens")
        return dict({k: d[k] for k in keys}, sessions=len(self.sessions), calls=n, peak_input=self.peak or None,
                    mean_input=round(self.details["request_input"] / n, 1) if n else None,
                    cost_usd=None if self.missing else round(self.cost, 8), unpriced_records=self.missing,
                    priced_usd=round(self.cost, 8), details=dict(self.details))


def _files(source):
    if source in (None, "freehand"):
        for path in session.sessions_dir().glob("*/log/journal.jsonl"):
            yield "freehand", path.parents[1].name, path
    if source in (None, "codex"):
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        for name in ("sessions", "archived_sessions"):
            for path in (home / name).rglob("rollout-*.jsonl"):
                yield "codex", path.stem.removeprefix("rollout-")[-36:], path
    if source in (None, "claude"):
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        for path in (home / "projects").rglob("*.jsonl"):
            yield "claude", path.stem, path


def _time(value):
    try:
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return float(value)
    except (OSError, TypeError, OverflowError, ValueError):
        return 0


def _limits(source, record, payload, timestamp, latest):
    raw = payload.get("rate_limits") or {}
    for key in ("primary", "secondary"):
        row = raw.get(key) or {}
        used = row.get("used_percent")
        if type(used) not in (float, int) or not math.isfinite(used):
            continue
        name = source + ":" + _model(raw.get("limit_id") or "default") + ":" + key
        if timestamp > latest.get(name, {}).get("observed_at", 0):
            latest[name] = dict(used_percent=used, window_minutes=_count(row.get("window_minutes")) or None,
                                resets_at=_count(row.get("resets_at")) or None, observed_at=timestamp)
    info = record.get("rate_limit_info") or record.get("rateLimitInfo") or {}
    value = info.get("utilization")
    if source == "claude" and type(value) in (float, int) and math.isfinite(value):
        name = "claude:" + _model(info.get("rate_limit_type") or info.get("rateLimitType"))
        if timestamp > latest.get(name, {}).get("observed_at", 0):
            latest[name] = dict(used_percent=value * 100, observed_at=timestamp,
                                resets_at=_count(info.get("resets_at") or info.get("resetsAt")) or None)


def _records(source, path, limits):
    model, records, total, since = "unknown", {}, None, 0
    if source == "freehand":
        try:
            info = json.loads((path.parents[1] / "session.json").read_text(encoding="utf-8"))
            since = _time(info.get("created"))  # A fork can include calls copied from its parent.
        except (OSError, ValueError):
            pass
    for row in stats._lines(path):
        if not isinstance(row, dict):
            continue
        if source == "freehand":
            if row.get("ts") and _time(row["ts"]) < since:
                continue
            if row.get("kind") == "model_call":
                model = _model(row.get("model") or row.get("request_model"))
                yield model, row, False
            elif row.get("kind") == "cache_keepalive" and row.get("ok"):
                yield _model(row.get("model") or model), row, False
            continue
        p = row.get("payload" if source == "codex" else "message") or {}
        if not isinstance(p, dict):
            continue
        kind = row.get("type")
        if p.get("rate_limits") or row.get("rate_limit_info") or row.get("rateLimitInfo"):
            _limits(source, row, p, _time(row.get("timestamp")), limits)
        if source == "claude" and kind == "assistant" and p.get("usage"):
            key = row.get("requestId") or p.get("id") or row.get("uuid") or len(records)
            records[key] = (_model(p.get("model")), p["usage"])
        elif source == "codex":
            if kind == "turn_context":
                model = _model(p.get("model"))
            elif kind == "token_usage_record" and p.get("usage"):
                key = p.get("response_id") or len(records)
                records[key] = (_model(p.get("model") or model), p["usage"])
            elif kind == "event_msg" and p.get("type") == "token_count":
                total = (p.get("info") or {}).get("total_token_usage") or total
    # Older Codex sessions can have only cumulative events. Never count each snapshot as a request.
    remainder = _tokens(total, source)[0] if total else None
    for name, row in records.values():
        if remainder is not None:
            remainder.subtract(_tokens(row, source)[0])
        yield name, row, False
    if remainder and min(remainder.values()) >= 0 and (remainder["input_tokens"] or remainder["output_tokens"]):
        yield model, dict(remainder), True


def collect(args):
    since = time.time() - 86400 * args.history_days if args.history_days else 0
    models, providers = defaultdict(Totals), defaultdict(Totals)
    total, limits, seen, skipped = Totals(), {}, set(), 0
    for source, sid, path in _files(args.history_source):
        if not sid.startswith(args.history_session or "") or (source, sid) in seen:
            continue
        try:
            if path.stat().st_mtime < since:
                continue
            seen.add((source, sid))
            snapshots = {}
            for name, row, aggregate in _records(source, path, snapshots):
                provider = _provider(source, name, row.get("provider"))
                if (args.history_provider and provider != args.history_provider
                        or args.history_model and args.history_model.lower() not in name.lower()):
                    continue
                counts, details = _tokens(row, source)
                if not counts["input_tokens"] and not counts["output_tokens"]:
                    continue
                cost, kind = row.get("cost_usd"), row.get("cost_source")
                if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                    cost, kind = None, "estimated"
                    rates = _rates(name)
                    if rates and not aggregate:
                        cost = agent.usage_cost(name, rates, counts["input_tokens"], counts["cached_tokens"],
                                                counts["cache_write_tokens"], counts["output_tokens"], details,
                                                row.get("service_tier"))
                elif kind not in ("reported", "estimated"):
                    kind = "logged"
                for bucket in (total, providers[provider], models[source, provider, name]):
                    bucket.add((source, sid), counts, details, cost, kind, aggregate)
            source_provider = {"codex": "openai", "claude": "anthropic"}.get(source)
            if not args.history_provider or args.history_provider == source_provider:
                for key, value in snapshots.items():
                    if value["observed_at"] > limits.get(key, {}).get("observed_at", 0):
                        limits[key] = value
        except (OSError, ValueError, AttributeError, TypeError, OverflowError):
            skipped += 1
    return dict(total=total.report(), providers={k: v.report() for k, v in providers.items()}, limits=limits,
                models=[dict(source=s, provider=p, model=m, usage=v.report())
                        for (s, p, m), v in sorted(models.items())],
                incomplete_files=skipped, basis="Local counters and API estimates, not subscription billing")


def run(args):
    if args.history_days is not None and (not math.isfinite(args.history_days) or args.history_days <= 0):
        print("--days must be a positive number", file=sys.stderr)
        return 2
    report = collect(args)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("AI History · " + report["basis"])
        for label, row in [("Total", report["total"]), *report["providers"].items(),
                           *((r["source"] + " / " + r["model"], r["usage"]) for r in report["models"])]:
            cost = f"${row['priced_usd']:.6f}"
            if row["unpriced_records"]:
                cost = cost + " (partial)" if row["priced_usd"] else "unpriced"
            print(f"{label} · {row['sessions']} sessions · {row['calls']} recorded calls · "
                  f"{row['total_tokens']:,} tokens · {cost}")
            print(f"  {row['input_tokens']:,} in ({row['fresh_tokens']:,} fresh, {row['cached_tokens']:,} read, "
                  f"{row['cache_write_tokens']:,} written) · {row['output_tokens']:,} out "
                  f"({row['reasoning_tokens']:,} reported reasoning)")
        for key, value in sorted(report["total"]["details"].items()):
            print(f"  {key.replace('_', ' ')}: {value:,}")
        for key, limit in report["limits"].items():
            observed = datetime.fromtimestamp(limit["observed_at"]).isoformat(timespec="seconds")
            print(f"{key} · {limit['used_percent']:g}% used (recorded {observed}, not live)")
        if report["incomplete_files"]:
            print(f"Incomplete files: {report['incomplete_files']}", file=sys.stderr)
    return int(bool(report["incomplete_files"]))
