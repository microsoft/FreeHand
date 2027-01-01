"""The model's context as it was before each message of the person, for a rewind or a branch to go back to.

A context edit can take the message out of the transcript, and then no position in the transcript is the right one.
So each message first saves the list of items before it. The list goes into the session's trace (see
runtime/calltrace.py), which stores an item once however often it is listed and is out of the model's reach. For a
message from before these lists were kept, the first request that carried it shows the same context.
"""
from __future__ import annotations

import base64
import contextlib
import difflib
import functools
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable

from freehand.runtime import calltrace, imagefiles, providers

KIND = "before_message"
BY_HAND = "between turns"                               # an edit made while no turn ran is the person's (/context)


def save(agent: Any, items: list[dict[str, Any]], when: float) -> None:
    """Keep *items*, the context before the message whose record in messages.json has the time *when*."""
    with contextlib.suppress(OSError):                  # a full disk must not stop the message itself
        agent.trace.note(None, KIND, time=when, provider=agent.provider.name,
                         items=[agent.trace.put(item) for item in items])


class Saved:
    """Reads the contexts back from a session's trace."""

    def __init__(self, session_dir: Path) -> None:
        d = calltrace.trace_dir(session_dir)
        self.blobs = d / "blobs.jsonl"
        self.places: dict[str, int] = {}                # where each item's line starts: a trace can be large
        with contextlib.suppress(FileNotFoundError), open(self.blobs, "rb") as f:
            at = 0
            for line in f:
                if line.startswith(b'{"h":"'):
                    self.places[line[6:70].decode("ascii", "replace")] = at
                at += len(line)
        self.events: list[dict[str, Any]] = []
        sent: list[str] = []
        with contextlib.suppress(FileNotFoundError), open(d / "requests.jsonl", encoding="utf-8") as f:
            for line in f:
                try:
                    event = json.loads(line)
                except ValueError:                      # a line cut by a crash mid-write
                    continue
                if event.get("kind") == "request":
                    event["list"] = sent = sent[:event["keep"]] + event["add"]
                if event.get("kind") in ("request", "edit", KIND):
                    self.events.append(event)

    def before(self, when: float | None, sent_at: float, until: float, is_message: Callable[[Any], bool],
               provider: str) -> list[dict[str, Any]] | None:
        """The context before a message, in the format of *provider*; None when the trace does not have it.
        *when* is the time in the message's record. Without a saved list, the message is looked for with *is_message*
        in the requests from *sent_at*, when it was sent, to *until*, when the next one was."""
        try:
            found = self._listed(when) or self._requested(sent_at, until, is_message)
            if found is None:
                return None
            at, hashes, source = found
            for event in self.events[at + 1:]:
                if event["kind"] == "edit" and event["when"] == BY_HAND:
                    hashes = _edited_by_hand(hashes, event)
            return providers.convert(self._load(hashes), source, provider)
        except (KeyError, ValueError, OSError):         # a damaged trace is the same as none
            return None

    def _listed(self, when: float | None) -> tuple[int, list[str], str] | None:
        at = next((i for i in reversed(range(len(self.events)))
                   if when is not None and self.events[i]["kind"] == KIND and self.events[i]["time"] == when), None)
        if at is None:
            return None
        listed = self.events[at]
        hashes, source = listed["items"], listed["provider"]
        # The turn first takes up what the person edited since the last one: that is what the message followed.
        while not listed.get("settled") and at + 1 < len(self.events) and self.events[at + 1].get("when") == BY_HAND:
            at += 1
            hashes = self.events[at]["after"]
        return at, hashes, source

    def _requested(self, sent_at: float, until: float,
                   is_message: Callable[[Any], bool]) -> tuple[int, list[str], str] | None:
        for at, event in enumerate(self.events):
            if event["kind"] != "request" or not sent_at <= event["ts"] < until:
                continue
            listed = event["list"]                      # from its end, where the message is: a list can be long
            end = next((i for i in reversed(range(len(listed))) if is_message(self._load([listed[i]])[0])), None)
            if end is None:                             # e.g. the request for a compaction summary
                continue
            start = int(bool(end) and self._load(listed[:1])[0].get("role") in ("system", "developer"))
            hashes = [self._kept(h) for h in listed[start:end]]
            if event["key"] == "input":
                return at, hashes, providers.RESPONSES
            if event["key"] == "items":
                return at, hashes, providers.COPILOT
            [frame] = self._load([event["frame"]])
            return at, hashes, providers.ANTHROPIC if "system" in frame else providers.CHAT
        return None

    def _kept(self, h: str) -> str:
        """The item as the transcript has it, for one as sent: an edit by hand names what it removed that way."""
        if h in self._with_ids:
            return self._with_ids[h]
        [item] = self._load([h])
        if item.get("role") == "user" and isinstance(item.get("content"), list):
            kept = _hash({**item, "content": _by_reference(item["content"])})
            return kept if kept in self.places else h
        return h

    @functools.cached_property
    def _with_ids(self) -> dict[str, str]:
        """Responses items are sent without their "id": from an item as sent to the one the transcript has."""
        out = {}
        with open(self.blobs, "rb") as f:
            for line in f:
                if b'"id":' not in line:
                    continue
                try:
                    blob = json.loads(line)
                except ValueError:
                    continue
                if isinstance(blob["v"], dict) and "id" in blob["v"]:
                    out[_hash({k: v for k, v in blob["v"].items() if k != "id"})] = blob["h"]
        return out

    def unlisted(self, session_dir: Path) -> dict[int, list[dict[str, Any]]]:
        """The contexts of the session's messages that have no saved list, by the place of the request they are from."""
        from freehand import export, ui                 # both import session, which imports this module
        try:
            records = json.loads((session_dir / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        listed = {event["time"] for event in self.events if event["kind"] == KIND}
        asked = [e for e in export.timeline(session_dir) if e["kind"] == "user" and not e.get("queued")]
        out: dict[int, list[dict[str, Any]]] = {}
        # Records line up with the newest messages.
        for n, (message, record) in enumerate(zip(reversed(asked), reversed(records))):
            when = record.get("time")
            if when is None or when in listed or not message.get("ts"):
                continue
            until = asked[-n]["ts"] if n else math.inf
            text = export.user_text(message["text"])
            with contextlib.suppress(KeyError, ValueError, OSError):        # a damaged trace is the same as none
                found = self._requested(message["ts"], until or math.inf,
                                        lambda item: export.user_text(ui.user_item_text(item)) == text)
                if found is not None:
                    at, hashes, source = found
                    out.setdefault(at, []).append({"kind": KIND, "time": when, "provider": source, "items": hashes,
                                                   "settled": True})
        return out

    def _load(self, hashes: list[str]) -> list[Any]:
        values = {}
        with open(self.blobs, "rb") as f:
            for h in set(hashes):
                f.seek(self.places[h])
                values[h] = json.loads(f.readline())["v"]
        return [values[h] for h in hashes]


def _hash(item: dict[str, Any]) -> str:
    """The name the trace gives *item*."""
    return hashlib.sha256(json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _by_reference(value: Any) -> Any:
    """*value* with its images as the transcript has those from a local file: by a reference to the saved copy."""
    if isinstance(value, list):
        return [_by_reference(v) for v in value]
    if isinstance(value, dict):
        if value.get("type") == "base64" and isinstance(value.get("data"), str):
            return {"type": "url", "url": _by_reference("data:image/;base64," + value["data"])}
        return {k: _by_reference(v) for k, v in value.items()}
    if isinstance(value, str) and value.startswith("data:image/") and ";base64," in value:
        data = base64.b64decode(value.split(";base64,", 1)[1])
        return imagefiles.PREFIX + hashlib.sha256(data).hexdigest()
    return value


def copy(src: Path, new: Path) -> None:
    """The saved contexts of session *src*, for its branch *new*, without the requests they were kept beside. So for
    the messages from before contexts were saved, the one their request shows is saved now."""
    saved, keep, needed = Saved(src), [], set()
    found = saved.unlisted(src)
    for at, event in enumerate(saved.events):
        for listed in found.get(at, []):
            keep.append(listed)
            needed.update(listed["items"])
        if event["kind"] == KIND:
            _, hashes, _ = saved._listed(event["time"])
            keep.append({**event, "items": hashes, "settled": True})
            needed.update(hashes)
        elif event["kind"] == "edit" and event["when"] == BY_HAND:
            keep.append(event)
            needed.update(event["added"])
    if not keep:
        return
    d = calltrace.trace_dir(new)
    d.mkdir(parents=True, exist_ok=True)
    with open(saved.blobs, "rb") as source, open(d / "blobs.jsonl", "ab") as out:
        for h in sorted(needed & set(saved.places), key=saved.places.__getitem__):
            source.seek(saved.places[h])
            out.write(source.readline())
    with open(d / "requests.jsonl", "a", encoding="utf-8") as f:
        f.writelines(json.dumps(event, ensure_ascii=False) + "\n" for event in keep)


def _edited_by_hand(hashes: list[str], edit: dict[str, Any]) -> list[str]:
    """*hashes* without what the person took out themselves later, e.g. a pasted password: a rewind does not bring that
    back. An item they rewrote is replaced by what they made of it."""
    removed, added = set(edit["removed"]), set(edit["added"])
    if removed.isdisjoint(hashes):
        return hashes
    out: list[str] = []
    after = edit["after"]
    for _, i, i_end, j, j_end in difflib.SequenceMatcher(None, hashes, after, autojunk=False).get_opcodes():
        rewritten = iter([h for h in after[j:j_end] if h in added])
        for h in hashes[i:i_end]:
            if h not in removed:
                out.append(h)
            elif (new := next(rewritten, None)) is not None:
                out.append(new)
    return out
