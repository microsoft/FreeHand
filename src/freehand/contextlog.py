"""What each context edit did, for a person to look at.

The model edits its own transcript; the call trace (runtime/calltrace.py) keeps what every edit removed and wrote,
outside every directory the model reads. This module reads that record and says, per edit, which items stayed, went,
came or changed, with the text of each change and what the model said just before it. Nothing here writes anything,
and nothing here is shown to the model.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any

from freehand import export
from freehand.runtime import calltrace
from freehand.runtime.agent import IMAGE_TOKENS_EST, IMAGE_TYPES, image_payload, text_size

LINE_MAX = 600               # characters of one line of an item: a minified file on one line is not read to its end
RUN_LINES = 6                # of a run of removed or added lines before the rest is folded: a cut tool output is
                             # two hundred removed lines, and the one line written in its place is what is read
FULL_LINES = 5000            # lines of one item's change, at most, when nothing is folded
MATCH_LINES = 3000           # past this, an item's two versions are shown one after the other, not matched line by line
SAID_MAX = 4000              # characters of what the model said, or of a command, before an edit
NEAR_S = 5.0                 # the journal and the trace record one edit within milliseconds of each other

_readers: dict[Path, tuple[tuple[int, int], calltrace.Reader]] = {}


def reader(d: Path) -> calltrace.Reader:
    """The trace of session *d*, read again only when it has grown (a trace is append-only). One is kept: a trace
    holds every image the session saw."""
    t = calltrace.trace_dir(d)
    sig = tuple((t / name).stat().st_size if (t / name).exists() else 0 for name in ("requests.jsonl", "blobs.jsonl"))
    held = _readers.get(t)
    if held is None or held[0] != sig:
        _readers.clear()
        _readers[t] = held = (sig, calltrace.Reader(t))       # type: ignore[assignment]
    return held[1]


# ---- one item, as a person reads it ----------------------------------------------------------------------------- #
def item_summary(item: Any) -> dict[str, Any]:
    """One item of the transcript for the context view: what it is, how big, and how it starts. The three APIs keep
    different shapes; this reads all of them."""
    size = len(json.dumps(item, ensure_ascii=False))
    kind, texts = "note", []
    if isinstance(item, dict):
        role, typ = item.get("role"), item.get("type")
        content = item.get("content")
        blocks = content if isinstance(content, list) else []
        types = {b.get("type") for b in blocks if isinstance(b, dict)}
        if typ == "reasoning" or types & {"thinking", "redacted_thinking"} and not types & {"text", "tool_use"}:
            kind = "reasoning"
        elif typ == "function_call" or role == "assistant" and (item.get("tool_calls") or "tool_use" in types):
            kind = "call"
        elif typ == "function_call_output" or role == "tool" or "tool_result" in types:
            kind = "result"
        elif role == "user":
            kind = "user"
        elif role == "assistant":
            kind = "assistant"
        if isinstance(content, str):
            texts.append(content)
        for b in blocks:
            if isinstance(b, dict):
                texts.append(str(b.get("text") or b.get("content") or (b.get("input") or {}).get("command") or ""))
        texts.append(str(item.get("output") or ""))
        texts += [str(part.get("text") or "") for part in item.get("summary") or [] if isinstance(part, dict)]
        if typ == "function_call":
            try:
                texts.append(str(json.loads(item.get("arguments") or "{}").get("command") or item.get("arguments")))
            except ValueError:
                texts.append(str(item.get("arguments")))
        for call in item.get("tool_calls") or []:
            texts.append(str((call.get("function") or {}).get("arguments") or ""))
    images = json.dumps(item).count('"input_image"') + json.dumps(item).count('"image"') if size < 5_000_000 else 0
    preview = " ".join(" ".join(t for t in texts if t).split())[:160]
    if kind == "user" and preview.startswith("[harness]"):
        kind = "note"
    return {"kind": kind, "chars": size, "preview": preview, "images": images}


def items_now(items: list[Any], tokens: int) -> list[dict[str, Any]]:
    """The transcript item by item, each with its share of *tokens*: the API counts tokens for the whole. A quarter
    of an item's characters when no request has reported usage yet."""
    rows = [item_summary(item) for item in items]
    total = sum(r["chars"] for r in rows) or 1
    for r in rows:
        r["tokens"] = round(tokens * r["chars"] / total) if tokens else round(r["chars"] / 4)
    return rows


def _scrub(value: Any) -> Any:
    """*value* without image data: base64 is neither read nor worth sending to a browser."""
    if isinstance(value, dict):
        if value.get("type") in IMAGE_TYPES:
            return _image_note(value)
        return {k: ("[kept encrypted]" if k in ("encrypted_content", "signature") and v else _scrub(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _image_note(part: dict[str, Any]) -> str:
    data = image_payload(part)
    if data.startswith(("http://", "https://")):
        return f"[image {data[:200]}]"
    return f"[image · {max(len(data) * 3 // 4 // 1024, 1):,} KB]"


def _call_text(name: Any, args: Any) -> str:
    """A tool call as the conversation shows it: the command for bash, the patch for apply_patch."""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return args
    if isinstance(args, dict):
        if isinstance(args.get("command"), str):
            return "$ " + args["command"]
        for key in ("patch", "input", "path"):
            if isinstance(args.get(key), str):
                return f"{name}: {args[key]}"
    return f"{name} {json.dumps(_scrub(args), ensure_ascii=False)}"


def _parts(content: Any) -> list[str]:
    """The text of a content value: a string, or a list of the three APIs' blocks."""
    if isinstance(content, str):
        return [content]
    out: list[str] = []
    for b in content if isinstance(content, list) else []:
        if isinstance(b, str):
            out.append(b)
        elif not isinstance(b, dict):
            out.append(json.dumps(b, ensure_ascii=False))
        elif b.get("type") in IMAGE_TYPES:
            out.append(_image_note(b))
        elif b.get("type") == "thinking":
            out.append(str(b.get("thinking") or ""))
        elif b.get("type") == "redacted_thinking":
            out.append("[reasoning the provider keeps encrypted]")
        elif b.get("type") == "tool_use":
            out.append(_call_text(b.get("name"), b.get("input")))
        elif b.get("type") == "tool_result":
            out += _parts(b.get("content"))
        elif isinstance(b.get("text"), str):
            out.append(b["text"])
        else:
            out.append(json.dumps(_scrub(b), ensure_ascii=False, indent=1))
    return out


def item_text(item: Any) -> str:
    """An item as text to read and to compare: what was said, the command, the output; an image is one line."""
    if not isinstance(item, dict):
        return json.dumps(item, ensure_ascii=False)
    typ, parts = item.get("type"), []
    if typ == "reasoning":
        parts = [str(p.get("text") or "") for p in item.get("summary") or [] if isinstance(p, dict)]
        if not any(parts) and item.get("encrypted_content"):
            parts = ["[reasoning the provider keeps encrypted]"]
    elif typ in ("function_call", "custom_tool_call"):
        parts = [_call_text(item.get("name"), item.get("arguments", item.get("input")))]
    elif typ in ("function_call_output", "custom_tool_call_output"):
        parts = _parts(item.get("output"))
    else:
        parts = _parts(item.get("content"))
        for call in item.get("tool_calls") or []:
            fn = call.get("function") or {} if isinstance(call, dict) else {}
            parts.append(_call_text(fn.get("name"), fn.get("arguments")))
    text = "\n".join(p for p in parts if p)
    return text if text else json.dumps(_scrub(item), ensure_ascii=False, indent=1)


def _identity(item: Any) -> tuple[str, str] | None:
    """What an item still is after the model rewrote it: the tool call it makes or answers."""
    if not isinstance(item, dict):
        return None
    if item.get("type") in ("function_call", "custom_tool_call") and item.get("call_id"):
        return "call", str(item["call_id"])
    if item.get("type") in ("function_call_output", "custom_tool_call_output") and item.get("call_id"):
        return "result", str(item["call_id"])
    if item.get("role") == "tool" and item.get("tool_call_id"):
        return "result", str(item["tool_call_id"])
    for call in item.get("tool_calls") or []:
        if isinstance(call, dict) and call.get("id"):
            return "call", str(call["id"])
    content = item.get("content")
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id"):
            return "result", str(b["tool_use_id"])
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id"):
            return "call", str(b["id"])
    return None


def _clip(line: str) -> str:
    return line if len(line) <= LINE_MAX else f"{line[:LINE_MAX]} … +{len(line) - LINE_MAX:,} characters"


def _lines(text: str) -> list[str]:
    return [_clip(line.expandtabs(4)) for line in text.splitlines()] or [""]


def text_diff(old: Any, new: Any) -> list[list[str]]:
    """How an item changed, line by line: [sign, text] with sign " ", "-", "+" or "@" (a gap between two places)."""
    a, b = _lines(item_text(old)), _lines(item_text(new))
    if a == b:                                   # the same words: what changed is in the item's other fields
        a, b = (_lines(json.dumps(_scrub(x), ensure_ascii=False, indent=1)) for x in (old, new))
    if max(len(a), len(b)) > MATCH_LINES:
        return [["-", line] for line in a] + [["+", line] for line in b]
    out: list[list[str]] = []
    for line in list(difflib.unified_diff(a, b, lineterm="", n=2))[2:]:
        if line.startswith("@@"):
            if out:
                out.append(["@", ""])
        else:
            out.append([line[:1], line[1:]])
    return out


def fold(lines: list[list[str]]) -> list[list[str]]:
    """*lines* of a change with each long run of removed or added lines cut to its start, and a ["…", "184 more
    removed lines"] row in place of the rest."""
    out: list[list[str]] = []
    i = 0
    while i < len(lines):
        j = i
        while j < len(lines) and lines[j][0] == lines[i][0]:
            j += 1
        what = {"-": "removed", "+": "added"}.get(lines[i][0])
        if what and j - i > RUN_LINES + 1:
            out += lines[i:i + RUN_LINES] + [["…", f"{j - i - RUN_LINES} more {what} lines"]]
        else:
            out += lines[i:j]
        i = j
    return out


# ---- one edit ---------------------------------------------------------------------------------------------------- #
def _before(r: calltrace.Reader, rec: dict[str, Any]) -> list[str]:
    """The item list an edit started from. A trace written before that list was recorded has what the edit removed
    and what it left; the request before the edit says where each removed item sat: at which place when the request
    was the transcript item for item, otherwise after which of the kept items."""
    if isinstance(rec.get("before"), list):
        return rec["before"]
    added, removed = set(rec["added"]), set(rec["removed"])
    kept = [h for h in rec["after"] if h not in added]
    sent = [q["list"] for q in r.requests.values() if q["ts"] <= rec["ts"]]
    asked = sent[-1] if sent else []
    if len(asked) == len(kept) + sum(1 for h in asked if h in removed) and removed <= set(asked):
        rest = iter(kept)                        # item for item what was asked (an API's ids are not sent back to it)
        return [h if h in removed else next(rest) for h in asked]
    after: dict[str | None, list[str]] = {}      # the removed items that followed each kept one (None: the start)
    last = None
    for h in asked:
        if h in removed:
            after.setdefault(last, []).append(h)
        elif h in kept:
            last = h
    placed = {h for hs in after.values() for h in hs}
    out = list(after.pop(None, []))
    for h in kept:
        out += [h] + after.pop(h, [])
    return out + [h for h in rec["removed"] if h not in placed]


def _rows(r: calltrace.Reader, rec: dict[str, Any]) -> list[dict[str, Any]]:
    """The items of an edit in reading order: {"op": kept | removed | added | changed, "old": hash, "new": hash}.
    Two items in the same place are one changed item when they are the same tool call or its result, or the edit
    replaced as many items as it wrote, each with one of its kind; otherwise the old ones went and new ones came."""
    before, after = _before(r, rec), rec["after"]
    rows: list[dict[str, Any]] = []
    kind = lambda h: item_summary(r.blobs.get(h))["kind"]                                    # noqa: E731
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        old, new = before[i1:i2], after[j1:j2]
        if tag == "equal":
            rows += [{"op": "kept", "old": h, "new": h} for h in new]
            continue
        pairs: dict[str, str] = {}
        ids = {_identity(r.blobs.get(h)): h for h in new}
        for h in old:
            key = _identity(r.blobs.get(h))
            if key is not None and key in ids:
                pairs[h] = ids.pop(key)
        left_old, left_new = [h for h in old if h not in pairs], [h for h in new if h not in pairs.values()]
        if len(left_old) == len(left_new) and all(kind(a) == kind(b) for a, b in zip(left_old, left_new)):
            pairs.update(zip(left_old, left_new))
        rows += [{"op": "changed", "old": h, "new": pairs[h]} if h in pairs
                 else {"op": "removed", "old": h, "new": None} for h in old]
        rows += [{"op": "added", "old": None, "new": h} for h in new if h not in pairs.values()]
    return rows


def _journal_edits(d: Path) -> list[dict[str, Any]]:
    return [ev for ev in export.journal(d) if ev.get("kind") in ("transcript_edit", "compaction")]


def _summary(r: calltrace.Reader, rec: dict[str, Any], n: int, noted: list[dict[str, Any]],
             rows: list[dict[str, Any]]) -> dict[str, Any]:
    size = lambda h: text_size(r.blobs.get(h))[0] if h else 0                                # noqa: E731
    count = lambda op: sum(1 for row in rows if row["op"] == op)                             # noqa: E731
    when = str(rec.get("when") or "")
    who = "you" if when == "between turns" else "compaction" if when == "compaction" else "model"
    wanted = "compaction" if who == "compaction" else "transcript_edit"
    near = [ev for ev in noted if ev["kind"] == wanted and abs(float(ev.get("ts") or 0) - rec["ts"]) <= NEAR_S]
    note = min(near, key=lambda ev: abs(ev["ts"] - rec["ts"])) if near else {}
    return {"n": n, "ts": rec["ts"], "turn": rec.get("turn"), "when": when, "who": who,
            "kept": count("kept"), "removed": count("removed"), "added": count("added"), "changed": count("changed"),
            "items_before": sum(1 for row in rows if row["old"]), "items_after": len(rec["after"]),
            "chars_before": sum(size(row["old"]) for row in rows), "chars_after": sum(size(row["new"]) for row in rows),
            "tokens_before": note.get("tokens_before"),
            "tokens_after": note.get("tokens_after_est", note.get("estimated_tokens_after")),
            "images_before": note.get("images_before"), "images_after": note.get("images_after"),
            "viewed": note.get("viewed") or None}


def history(d: Path) -> list[dict[str, Any]]:
    """Every context edit of session *d*, oldest first: who made it, in which turn, and how much it changed. "n"
    names an edit for detail(); it does not change as the session goes on."""
    r = reader(d)
    noted = _journal_edits(d)
    return [_summary(r, rec, n, noted, _rows(r, rec)) for n, rec in enumerate(r.edits, 1)]


def _said(r: calltrace.Reader, rec: dict[str, Any]) -> dict[str, Any]:
    """What the model wrote in the reply that made an edit: its words, its reasoning where the provider shows it,
    and the commands it ran (those that name the transcript, when any does). The model's own account of the edit."""
    if rec.get("when") in ("between turns", "compaction"):
        return {}
    asked = [q["n"] for q in r.requests.values() if q["ts"] <= rec["ts"]]
    if not asked:
        return {}
    said: list[str] = []
    thought: list[str] = []
    commands: list[str] = []

    def read(part: Any) -> None:                 # an item, or one block of it: Claude's reply is recorded as blocks
        if not isinstance(part, dict):
            return
        kind, content = part.get("type"), part.get("content")
        if kind == "reasoning":
            thought.extend(str(p.get("text") or "") for p in part.get("summary") or [] if isinstance(p, dict))
        elif kind == "thinking":
            thought.append(str(part.get("thinking") or ""))
        elif kind in ("function_call", "custom_tool_call"):
            commands.append(_call_text(part.get("name"), part.get("arguments", part.get("input"))))
        elif kind == "tool_use":
            commands.append(_call_text(part.get("name"), part.get("input")))
        elif isinstance(part.get("text"), str):
            said.append(part["text"])
        if isinstance(content, str) and part.get("role") == "assistant":
            said.append(content)
        for block in content if isinstance(content, list) else []:
            read(block)
        for call in part.get("tool_calls") or []:
            fn = call.get("function") or {} if isinstance(call, dict) else {}
            commands.append(_call_text(fn.get("name"), fn.get("arguments")))

    for item in r.output(asked[-1]) or []:
        read(item)
    if not any(thought):
        thought = [str(x.get("text") or "") for x in r.notes if x.get("kind") == "summary" and x.get("n") == asked[-1]]
    naming = [c for c in commands if "transcript" in c]
    short = lambda xs: "\n\n".join(x.strip() for x in xs if x and x.strip())[:SAID_MAX]      # noqa: E731
    return {"said": short(said), "thought": short(thought), "commands": [c[:SAID_MAX] for c in naming or commands]}


def detail(d: Path, n: int, full: bool = False) -> dict[str, Any] | None:
    """Edit *n* of history(): its summary, what the model said before it, and every item in order with what
    happened to it. A changed item carries its diff, a removed or added one its text, as "lines"; long runs are
    folded ("folded" says so) unless *full*. None when the session has no such edit."""
    r = reader(d)
    if not 1 <= n <= len(r.edits):
        return None
    rec = r.edits[n - 1]
    found = _rows(r, rec)
    head = _summary(r, rec, n, _journal_edits(d), found)
    # an item's share of the tokens the API counted for the whole context before the edit; a quarter of its
    # characters when no request had reported usage
    per_char = head["tokens_before"] / head["chars_before"] if head["tokens_before"] and head["chars_before"] else 0.25

    def tokens(item: Any) -> int:
        chars, images = text_size(item)
        return round(chars * per_char) + images * IMAGE_TOKENS_EST

    out: list[dict[str, Any]] = []
    for row in found:
        old, new = r.blobs.get(row["old"]) if row["old"] else None, r.blobs.get(row["new"]) if row["new"] else None
        shown = item_summary(new if row["new"] else old)
        entry = {"op": row["op"], "kind": shown["kind"], "tokens": tokens(new if row["new"] else old),
                 "preview": shown["preview"], "images": shown["images"]}
        lines: list[list[str]] = []
        if row["op"] == "changed":
            entry["tokens_before"] = tokens(old)
            lines = text_diff(old, new)
        elif row["op"] != "kept":
            sign = "-" if row["op"] == "removed" else "+"
            lines = [[sign, line] for line in _lines(item_text(old if row["op"] == "removed" else new))]
        if row["op"] != "kept":
            shown_lines = lines[:FULL_LINES] if full else fold(lines)
            if len(lines) > FULL_LINES and full:
                shown_lines.append(["…", f"{len(lines) - FULL_LINES} more lines"])
            entry["lines"], entry["folded"] = shown_lines, not full and len(shown_lines) < len(lines)
        out.append(entry)
    return {**head, "edits": len(r.edits), "items": out, **_said(r, rec)}
