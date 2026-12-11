"""A lossless record of what the model was sent and what came back, cheap enough to keep for every call.

The trace lives outside every directory the model reads or edits (trace_dir()): it holds the context the model
removed, so the model must not be able to look it up there. Two files:

    blobs.jsonl      every distinct JSON value once, keyed by the sha256 of its JSON: {"h": ..., "v": ...}
    requests.jsonl   per attempt to call the model, a request line and then its outcome:
        {"n": 7, "kind": "request", "ts": ..., "turn": 5, "frame": h, "key": "input", "keep": 41, "add": [h, ...],
         "items": 43, "sha": ..., "bytes": ...}
        {"n": 7, "kind": "response", "ts": ..., "ok": true, "latency_s": ..., "output": [h, ...], "usage": {...}}
        {"n": 8, "kind": "response", "ts": ..., "ok": false, "status": 429, "error": "<the whole error body>"}
                     per context edit, the hashes it removed, added (what the model wrote) and the list after it:
        {"kind": "edit", "ts": ..., "turn": 9, "when": "mid-turn", "removed": [h, ...], "added": [h, ...], "after": [...]}
                     and notes about a request, such as a streamed reasoning summary:
        {"n": 7, "kind": "summary", "ts": ..., "text": "**Checking the tests** ..."}
    A Claude request line may also carry "cache_points": [i, ...]: the items that were sent with a
    prompt-cache breakpoint on their last block. The items are stored unmarked, so a breakpoint that moves from call
    to call does not make an unchanged item look edited; body() puts the breakpoints back.

A request is its frame (everything but the item list: model, instructions, tools, settings) with the item list put
back under `key`; the list is the first `keep` items of the previous request's list followed by `add`. Retries and
the usual append-only growth therefore cost a few hashes per call, and the transcript's items are stored once however
often they are sent. `sha` is the sha256 of json.dumps(request), the bytes sent over HTTP, so rebuild() can be checked.

Nothing here is shown to the model; the record only grows (resumed sessions continue it).
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path, PurePath
from typing import Any, Iterator, TypeVar

HOLE = "<items>"                                       # where the item list sits in a stored frame
_Path = TypeVar("_Path", bound=PurePath)


def trace_dir(root: _Path) -> _Path:
    """Where the trace of a run rooted at *root* goes: beside it, never inside. A Freehand session
    ($FREEHAND_HOME/sessions/<id>) uses $FREEHAND_HOME/trace/<id>; anything else a hidden sibling, .<name>.trace."""
    if root.parent.name == "sessions":
        return root.parent.parent / "trace" / root.name
    return root.parent / f".{root.name}.trace"


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))   # key order kept: a rebuilt request is exact


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def mark_cache_points(items: list[Any], points: list[int] | None) -> list[Any]:
    """*items* with a prompt-cache breakpoint on the last content block of each item in *points*; the items passed in
    are not changed."""
    if not points:
        return items
    out = list(items)
    for i in points:
        content = list(out[i]["content"])
        content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}
        out[i] = {**out[i], "content": content}
    return out


class Trace:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.blobs, self.requests = self.dir / "blobs.jsonl", self.dir / "requests.jsonl"
        self.seen: set[str] = set()
        self.n, self.last = 0, []                       # the last request's number and item hashes
        if self.blobs.exists():
            with open(self.blobs, encoding="utf-8") as f:
                for line in f:
                    if line.startswith('{"h":"'):
                        self.seen.add(line[6:70])
        for rec in _lines(self.requests):
            if rec.get("kind") == "request":
                self.n, self.last = rec["n"], self.last[:rec["keep"]] + rec["add"]

    def put(self, value: Any) -> str:
        text = _json(value)
        h = _sha(text)
        if h not in self.seen:
            with open(self.blobs, "a", encoding="utf-8") as f:
                f.write(f'{{"h":"{h}","v":{text}}}\n')
            self.seen.add(h)
        return h

    def request(self, body: dict[str, Any], key: str, turn: int, cache_points: list[int] | None = None) -> int:
        """Record a request about to be sent (its items unmarked, *cache_points* beside them); returns its number for
        response()."""
        hs = [self.put(it) for it in body.get(key) or []]
        keep = 0
        while keep < min(len(hs), len(self.last)) and hs[keep] == self.last[keep]:
            keep += 1
        sent = {**body, key: mark_cache_points(body.get(key) or [], cache_points)} if cache_points else body
        raw = json.dumps(sent).encode("utf-8")
        self.n += 1
        self._write({"n": self.n, "kind": "request", "ts": round(time.time(), 3), "turn": turn,
                     "frame": self.put({k: HOLE if k == key else v for k, v in body.items()}), "key": key,
                     "keep": keep, "add": hs[keep:], "items": len(hs), "sha": _sha(raw), "bytes": len(raw),
                     **({"cache_points": list(cache_points)} if cache_points else {})})
        self.last = hs
        return self.n

    def response(self, n: int, ok: bool, **fields: Any) -> None:
        if isinstance(fields.get("output"), list):
            fields["output"] = [self.put(it) for it in fields["output"]]
        self._write({"n": n, "kind": "response", "ts": round(time.time(), 3), "ok": ok, **fields})

    def note(self, n: int | None, kind: str, **fields: Any) -> None:
        """Something else about request n, e.g. a streamed reasoning summary ("summary", text=...)."""
        self._write({"n": n, "kind": kind, "ts": round(time.time(), 3), **fields})

    def edit(self, turn: int, when: str, old: list[dict[str, Any]], new: list[dict[str, Any]]) -> None:
        """A context edit: the items before it (`old`, without this turn's tail) and after it (`new`)."""
        before, after = [self.put(it) for it in old], [self.put(it) for it in new]
        in_before, in_after = set(before), set(after)
        self._write({"kind": "edit", "ts": round(time.time(), 3), "turn": turn, "when": when,
                     "removed": [h for h in before if h not in in_after], "added": [h for h in after if h not in in_before],
                     "after": after})

    def _write(self, rec: dict[str, Any]) -> None:
        with open(self.requests, "a", encoding="utf-8") as f:
            f.write(_json(rec) + "\n")


# ---- reading ---------------------------------------------------------------------------------------------------- #
def _lines(path: Path) -> Iterator[dict[str, Any]]:
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return
    with f:
        for line in f:
            try:
                yield json.loads(line.decode("utf-8"))
            except (UnicodeError, ValueError):         # a line cut by a crash mid-write
                continue


def _records(path: Path) -> Iterator[tuple[int, bytes, dict[str, Any] | None]]:
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        return
    except OSError:
        yield 0, b"", None
        return
    with f:
        for line_no, line in enumerate(f, 1):
            try:
                record = json.loads(line.decode("utf-8"))
                yield line_no, line, record if isinstance(record, dict) else None
            except (UnicodeError, ValueError):
                yield line_no, line, None


class Reader:
    """Rebuilds what a run's model calls sent and received, and what its context edits did, from its trace dir."""

    def __init__(self, directory: Path) -> None:
        d = Path(directory)
        self.blobs: dict[str, Any] = {}
        self.requests: dict[int, dict[str, Any]] = {}
        self.responses: dict[int, list[dict[str, Any]]] = {}
        self.edits: list[dict[str, Any]] = []
        self.notes: list[dict[str, Any]] = []             # e.g. reasoning summaries
        self.events: list[dict[str, Any]] = []
        self.gaps: list[dict[str, Any]] = []
        for line_no, _line, rec in _records(d / "blobs.jsonl"):
            if rec is None:
                self.gaps.append({"code": "trace_truncated", "message": f"Invalid blob record at line {line_no}."})
                continue
            if isinstance(rec.get("h"), str) and "v" in rec:
                self.blobs[rec["h"]] = rec["v"]
            else:
                self.gaps.append({"code": "trace_invalid_record", "message": f"Invalid blob record at line {line_no}."})
        last: list[str] = []
        previous = 0
        delta_valid = True
        for line_no, _line, rec in _records(d / "requests.jsonl"):
            if rec is None:
                self.gaps.append({"code": "trace_truncated", "message": f"Invalid request record at line {line_no}."})
                delta_valid = False
                continue
            self.events.append(rec)
            kind = rec.get("kind")
            if kind == "request":
                try:
                    n, keep, added = rec["n"], rec["keep"], rec["add"]
                    if (type(n) is not int or n <= previous or type(keep) is not int or keep < 0 or keep > len(last)
                            or not isinstance(added, list) or not all(isinstance(item, str) for item in added)):
                        raise ValueError
                    self.requests[n] = rec
                    if n != previous + 1:
                        self.gaps.append({"code": "request_sequence_gap", "message": "Trace request numbers skip.",
                                          "request": n})
                        delta_valid = False
                    previous = n
                    if keep and not delta_valid:
                        raise ValueError
                    rec["list"] = last = last[:keep] + added
                    if type(rec.get("items")) is not int or len(last) != rec["items"]:
                        rec.pop("list")
                        raise ValueError
                    delta_valid = True
                    if not isinstance(rec.get("frame"), str) or not isinstance(rec.get("key"), str):
                        raise ValueError
                    for blob in [rec.get("frame"), *rec["list"]]:
                        if blob not in self.blobs:
                            self.gaps.append({
                                "code": "missing_blob",
                                "message": "A request refers to a missing trace blob.",
                                "request": n,
                            })
                except (KeyError, TypeError, ValueError):
                    delta_valid = False
                    self.gaps.append({
                        "code": "trace_invalid_record",
                        "message": f"Invalid request record at line {line_no}.",
                    })
            elif kind == "edit":
                self.edits.append(rec)
                refs = [rec.get(key) for key in ("removed", "added", "after")]
                if not all(isinstance(value, list) and all(isinstance(h, str) for h in value) for value in refs):
                    self.gaps.append({
                        "code": "trace_invalid_record",
                        "message": f"Invalid context edit record at line {line_no}.",
                    })
                    continue
                for blob in refs[0] + refs[1] + refs[2]:
                    if blob not in self.blobs:
                        self.gaps.append({
                            "code": "missing_blob",
                            "message": "A context edit refers to a missing trace blob.",
                        })
            elif kind == "response":
                n = rec.get("n")
                if type(n) is int and type(rec.get("ok")) is bool:
                    self.responses.setdefault(n, []).append(rec)
                    for blob in rec.get("output", []) if isinstance(rec.get("output"), list) else []:
                        if not isinstance(blob, str) or blob not in self.blobs:
                            self.gaps.append({
                                "code": "missing_blob",
                                "message": "A response refers to a missing trace blob.",
                                "request": n,
                            })
                else:
                    self.gaps.append({
                        "code": "trace_invalid_record",
                        "message": f"Invalid response record at line {line_no}.",
                    })
            else:
                self.notes.append(rec)
        for n in self.responses.keys() - self.requests.keys():
            self.gaps.append({
                "code": "unmatched_response",
                "message": "A model response has no recorded request.",
                "request": n,
            })

    def body(self, n: int) -> dict[str, Any]:
        """Request n exactly as it was sent."""
        rec = self.requests[n]
        frame = self.blobs[rec["frame"]]
        if not isinstance(frame, dict) or not isinstance(rec["key"], str):
            raise ValueError("Invalid trace request frame")
        frame = dict(frame)
        items = [self.blobs[h] for h in rec["list"]]
        points = rec.get("cache_points", [])
        if not isinstance(points, list) or any(
            type(i) is not int or not 0 <= i < len(items) or not isinstance(items[i], dict)
            or not isinstance(items[i].get("content"), list) or not items[i]["content"]
            or not isinstance(items[i]["content"][-1], dict) for i in points
        ):
            raise ValueError("Invalid trace cache points")
        frame[rec["key"]] = mark_cache_points(items, points)
        return frame

    def check(self, n: int) -> bool:
        return _sha(json.dumps(self.body(n)).encode("utf-8")) == self.requests[n]["sha"]

    def response_output(self, rec: dict[str, Any]) -> list[Any] | dict[str, Any] | None:
        output = rec.get("output")
        if isinstance(output, dict):
            return output
        if isinstance(output, list) and all(isinstance(h, str) and h in self.blobs for h in output):
            return [self.blobs[h] for h in output]
        return None

    def output(self, n: int) -> list[Any] | dict[str, Any] | None:
        rec = next((rec for rec in reversed(self.responses.get(n, [])) if rec.get("ok")), None)
        return self.response_output(rec) if rec is not None else None
