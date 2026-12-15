"""Cache policy for the stateless Responses transport. No provider extensions."""

from __future__ import annotations

import hashlib
import itertools
import re

VERSION = 1
GUIDE = (
    "Keep history append-only. To inspect an image, append a user message with {image_part} to "
    "$FREEHAND_SESSION/transcript.json. Leave previous messages intact.\n\n"
    "Reuse recent file and tool results when still current. Scope searches and logs to the facts needed, "
    "batch independent reads, and request a full schema only for a tool you need. Recheck changed files "
    "and verify edits. When finished, reply with the result and its location."
)


def enabled(a):
    return a.cfg.get("provider") == "openai-responses" and a.cfg.get("cache_optimization") is True


def lean_tools(specs):
    props = specs[0]["parameters"]["properties"]
    props["description"]["description"] = (
        "Required: describe the action in the person's language, active voice, usually 4–8 words. "
        "Keep necessary context. No command text, flags, paths, 'complex' or 'risk'."
    )
    props["command"]["description"] = (
        "Prefer short, scoped commands. Batch independent reads. Reuse saved helpers instead of "
        "repeating scripts or schemas. Request only needed fields and line ranges."
    )
    props["timeout_s"]["description"] = "Seconds. Omit for configured default."
    return specs


def configure(a, explicit):
    if not enabled(a):
        return
    if "status_line" not in explicit:
        a.cfg["status_line"] = False  # keep the status in the UI/log only
    # Keep the person's compaction choice and any explicit budgets.
    opts = explicit.get("compaction")
    window = a.cfg.get("context_window")
    if isinstance(opts, dict) and opts.get("enabled") and isinstance(window, int) and window >= 100000:
        a.cfg["compaction"] = {"reserve_tokens": 24576, "keep_recent_tokens": 24000, **opts}


def system(a, raw):
    if not enabled(a) or a.meta.get("cache_policy") != VERSION:
        return raw
    # Only replace the stock guidance. A customized system prompt stays authoritative.
    end = "so say what was produced and where.\n"
    if hashlib.sha256(raw.encode()).hexdigest() not in DEFAULT_TEMPLATES:
        return raw
    i = raw.find(end)
    if i < 0 or "Your editable context" not in raw:
        return raw
    i += len(end)
    return raw[: raw.index("Your editable context")] + GUIDE + "\n" + raw[i:]


def concise(a, text, path):
    """Shorten only a new, successful, complete output. The full file remains available."""
    if len(text) < 800 or not enabled(a):
        return text
    clean = text.rstrip("\n")
    for it in reversed(a.items[-96:]):
        if it.get("type") != "function_call_output" or not isinstance(it.get("output"), str):
            continue
        body, _, tail = it["output"].rpartition("\n")
        if body == clean and re.fullmatch(r"\[exit 0, [0-9.]+s\]", tail):
            return f"[Output identical to call {it.get('call_id')}. Full output: {path}]"
    if len(text) > 400000 or text.count("\n") > 30000:
        return text
    # Keep order, count and complete lines. Never filter errors or rerun commands from a cache.
    lines = []
    for line, group in itertools.groupby(text.splitlines(keepends=True)):
        count = sum(1 for _ in group)
        if count >= 5 and len(line) * (count - 1) >= 300:
            lines.extend([line, f"[previous line repeated {count - 1} more times]\n"])
        else:
            lines.append(line * count)
    out = "".join(lines)
    if len(out) + len(str(path)) + 60 < len(text):
        return out + f"\n[Full output: {path}]\n"
    return overlap(a, clean, path) or text


def stamp(path):
    try:
        s = path.stat()
    except OSError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def prepare_compaction(a, c, keep, force):
    """Carry a short first task and its project instructions through every generation."""
    items = a.items
    pins = 0
    if enabled(a):
        # Only pin whole instruction messages. Never split a call/result group or pin summaries.
        budget = min(8192, int(a.cfg.get("context_window") or 100000) // 8)
        for item in items:
            role = item.get("role")
            if role not in ("system", "developer", "user") or any(c.calls_and_results(item)):
                break
            if role == "user" and not c.user_start(item):
                break
            if any(isinstance(b, dict) and b.get("type") == "input_image" for b in item.get("content") or []):
                break
            budget -= c.estimate(item)
            if budget < 0:
                break
            pins += 1
            if role == "user":
                break
    prepared = c.prepare(items[pins:], keep)
    if not prepared and force and pins:
        # Preserve the task where possible. One giant first turn can require a full summary.
        pins = 0
        prepared = c.prepare(items, keep)
    if prepared:
        prepared["pinned"] = items[:pins]
    return prepared


# Only known, unedited Freehand 0.1.5 templates qualify. Never lower the priority
# of a custom instruction or move user/project text into a privileged message.
DEFAULT_TEMPLATES = frozenset(
    (
        "aea7a9a804c2c1fa32fc42b90b36dd4cc49cc320afddf1f8ea624766e010802c",
        "04890c662a436586f76a1bb2cbfed02d704159aa2cb3e28d14e01c41ed88d134",
        "b7edc5c4d0c93a1422b62048e226388cd5cfb7d1d7014617f7d5894ea8a73df6",
        "b470f753f6fcb5b8c17b3d761eb8eeab4eb2507192afbf6cc68e17051ca92f0a",
    )
)


def overlap(a, clean, path):
    """Replace only verified, contiguous complete lines present in the recent active window.
    Prior references are never used as a source. The command has already run.
    """
    if not 1200 <= len(clean) <= 40000 or clean.count("\n") > 3000 or "\x00" in clean:
        return None
    lines = clean.split("\n")
    if len(lines) < 8:
        return None
    candidates = {}
    size = sources = 0
    for it in reversed(a.items[-72:]):
        if it.get("type") != "function_call_output":
            continue
        raw = it.get("output")
        cid = it.get("call_id")
        if not isinstance(raw, str) or not isinstance(cid, str) or not 1200 <= len(raw) <= 40100:
            continue
        body, _, tail = raw.rpartition("\n")
        if (
            not re.fullmatch(r"\[exit 0, [0-9.]+s\]", tail)
            or "[Full output:" in body
            or "chars truncated" in body
            or "[Preview truncated;" in body
            or body.count("\n") > 3000
        ):
            continue
        src = body.split("\n")
        for pos in range(len(src) - 7):
            key = tuple(src[pos : pos + 8])
            if key not in candidates:
                candidates[key] = (cid, src, pos)
        size += len(raw)
        sources += 1
        if sources >= 12 or size > 120000:
            break
    out = []
    i = matches = 0
    while i < len(lines):
        found = candidates.get(tuple(lines[i : i + 8]))
        if found and matches < 4:
            cid, src, pos = found
            count = 8
            while pos + count < len(src) and i + count < len(lines) and lines[i + count] == src[pos + count]:
                count += 1
            if sum(len(s) for s in lines[i : i + count]) >= 1200:
                out.append(f"[{count} identical lines from call {cid}, lines {pos + 1}-{pos + count}]")
                i += count
                matches += 1
                continue
        out.append(lines[i])
        i += 1
    if matches:
        result = "\n".join(out) + f"\n[Full output: {path}]\n"
        if len(result) + 600 < len(clean):
            return result
    return None
