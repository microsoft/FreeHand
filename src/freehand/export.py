"""A session's history from its journal, for the resume replay and the HTML export.

The journal records everything that happened, including what the model later cut from its own context. Attached
images are stored in the session's images/ directory in the order they were sent; each user entry says how many it
carried.
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

from freehand import __version__, session
from freehand.runtime.agent import image_mime

MAX_OUTPUT_LINES = 400
BASH_OUTPUT_MAX_BYTES = 256_000  # read at most head+tail bytes before UTF-8 decoding; full output stays on disk
IMAGE_MAX_BYTES = 8_000_000      # images over this size are omitted from HTML export before reading


def journal(d: Path) -> Iterator[dict[str, Any]]:
    try:
        with (d / "log" / "journal.jsonl").open(encoding="utf-8", errors="replace") as stream:
            for raw in stream:
                try:
                    yield json.loads(raw)
                except ValueError:
                    continue
    except FileNotFoundError:
        return


def _args(raw: str, known: dict[str, Any] | None = None) -> dict[str, Any]:
    """A tool call's arguments from the journal. Before 0.1 the journal kept only the first 3000 characters of their
    JSON (with non-ASCII escaped, so a few hundred characters of Chinese); such a call is found whole in transcript.json
    when it is still there (`known`), otherwise its first string value is read as far as it goes ("_partial")."""
    try:
        args = json.loads(raw or "{}")
        return args if isinstance(args, dict) else {}
    except ValueError:
        pass
    if known and raw in known:
        return known[raw]
    m = re.match(r'\{"(\w+)": "', raw)
    if m:
        body = raw[m.end():]
        for cut in range(0, 8):                       # back off past a half-written escape at the cut
            try:
                return {m.group(1): json.loads('"' + body[:len(body) - cut] + '"'), "_partial": True}
            except ValueError:
                continue
    return {"_truncated": raw}


def user_text(text: str) -> str:
    """A message as the person wrote it: without the project context Freehand put before the first one (only there;
    a "</context>" inside a pasted text stays)."""
    if text.startswith("<context>"):
        text = text.split("</context>", 1)[1] if "</context>" in text else ""
    return text.strip()


OLD_TEXT_CUT = 4000                                    # before 0.1 the journal kept this many characters of a reply


def _known_calls(d: Path) -> dict[str, Any]:
    """Tool calls and replies still in transcript.json, keyed the way the old journal cut them, to restore them."""
    try:
        data = json.loads((d / "transcript.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, Any] = {}
    for it in (data.get("items") if isinstance(data, dict) else data) or []:
        if isinstance(it, dict) and it.get("role") == "assistant" and isinstance(it.get("content"), list):
            text = "".join(str(c.get("text") or "") for c in it["content"] if isinstance(c, dict))
            if len(text) > OLD_TEXT_CUT:
                out["text:" + text[:OLD_TEXT_CUT]] = text
        if isinstance(it, dict) and isinstance(it.get("arguments"), str):
            try:
                args = json.loads(it["arguments"])
            except ValueError:
                continue
            if isinstance(args, dict):
                out[json.dumps(args)[:3000]] = args
    return out


def timeline(d: Path, events: Iterable[dict[str, Any]] | None = None, first: int = 0) -> Iterator[dict[str, Any]]:
    """Entries: user, shared, assistant, reasoning, bash, apply_patch, view_image, finish, edit, interrupt, refusal,
    changes, step, turn_end. A rewind (Esc Esc) takes back everything from the message it went back before."""
    out: list[dict[str, Any]] = []
    for e in _timeline(d, journal(d) if events is None else events):
        if e["kind"] != "rewind":
            out.append(e)
            continue
        starts = [i for i, x in enumerate(out) if x["kind"] == "user" and not x.get("queued")]
        n = max(0, int(e.get("users") or 0) - first)
        del out[starts[n] if n < len(starts) else len(out):]
    yield from out


def _timeline(d: Path, events: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    pending: dict[str, Any] | None = None
    # Only old, clipped entries need a (potentially large) transcript to recover the missing text.
    known = None
    for ev in events:
        kind = ev.get("kind")
        if kind in ("user", "interrupt", "assistant", "rewind") and pending:   # a tool call that never got a result
            pending["stopped"] = kind == "interrupt"
            yield pending
            pending = None
        if kind == "user":
            text = str(ev.get("text", ""))
            if ev.get("context_only"):
                yield {"kind": "shared", "text": text}
            else:
                yield {"kind": "user", "text": user_text(text), "queued": bool(ev.get("queued")),
                       "images": int(ev.get("images") or 0), "ts": ev.get("ts")}
        elif kind == "assistant":
            text = str(ev.get("text", ""))
            if len(text) == OLD_TEXT_CUT and known is None:
                known = _known_calls(d)
            whole = known.get("text:" + text) if known and len(text) == OLD_TEXT_CUT else None
            yield {"kind": "assistant", "text": whole or text, "partial": len(text) == OLD_TEXT_CUT and not whole,
                   "ts": ev.get("ts")}
        elif kind == "tool_call":
            if pending:
                yield pending
            raw = str(ev.get("args") or "")
            if len(raw) == 3000 and known is None:
                known = _known_calls(d)
            args = _args(raw, known)
            if ev.get("tool") == "finish":          # sessions recorded while the model ended a task with finish
                pending = None
                yield {"kind": "finish", "summary": str(args.get("summary", "")), "partial": bool(args.get("_partial")),
                       "ts": ev.get("ts")}
            else:
                pending = {"kind": str(ev.get("tool")), "args": args, "result": None}
        elif kind == "tool_result":
            if pending and pending["kind"] == ev.get("tool"):
                pending["result"] = ev
                yield pending
                pending = None
        elif kind == "transcript_edit":
            yield {"kind": "edit", "you": ev.get("when") == "between turns", "before": ev.get("items_before"),
                   "after": ev.get("items_after"), "tokens_before": ev.get("tokens_before"),
                   "tokens_after_est": ev.get("tokens_after_est"), "images_before": ev.get("images_before"),
                   "images_after": ev.get("images_after"), "viewed": ev.get("viewed")}
        elif kind in ("compaction", "compaction_failed"):
            yield {"kind": kind, **{k: ev.get(k) for k in ("tokens_before", "estimated_tokens_after", "error", "archive")}}
        elif kind == "interrupt":
            yield {"kind": "interrupt", "ts": ev.get("ts")}
        elif kind == "reasoning":
            yield {"kind": "reasoning", "text": str(ev.get("text", "")), "ts": ev.get("ts")}
        elif kind == "changes":                      # the files a turn changed, as the web interface recorded them
            yield {"kind": "changes", "files": ev.get("files") or [], "commit": ev.get("commit"), "to": ev.get("to")}
        elif kind == "rewind":
            yield {"kind": "rewind", "users": ev.get("users")}
        elif kind == "refusal":
            yield {"kind": "refusal", "details": ev.get("details")}
        elif kind == "turn_end":
            yield {"kind": "turn_end", "status": ev.get("status"), "summary": ev.get("summary", ""),
                   "ts": ev.get("ts")}
        elif kind == "model_call":
            yield {"kind": "step", **{k: ev.get(k) for k in ("model", "input_tokens", "cached_tokens", "output_tokens")}}
    if pending:
        yield pending


def _trim_utf8_end(data: bytes) -> bytes:
    """Drop an incomplete trailing UTF-8 sequence so a byte-bounded head does not introduce U+FFFD."""
    n = len(data)
    if not n:
        return data
    i = n - 1
    while i >= max(0, n - 4) and (data[i] & 0xC0) == 0x80:
        i -= 1
    if i < 0:
        return data
    lead = data[i]
    if lead < 0x80:
        return data
    need = 2 if (lead & 0xE0) == 0xC0 else 3 if (lead & 0xF0) == 0xE0 else 4 if (lead & 0xF8) == 0xF0 else 0
    return data[:i] if need and (n - i) < need else data


def _trim_utf8_start(data: bytes) -> bytes:
    """Drop leading UTF-8 continuation bytes so a byte-bounded tail starts on a character boundary."""
    i = 0
    limit = min(len(data), 3)
    while i < limit and (data[i] & 0xC0) == 0x80:
        i += 1
    return data[i:]


def _output_body_start(stream: Any, command: str | None, *, require_dollar: bool = False) -> int:
    """Byte offset where a command's output body starts, after the leading '$ command\n' header."""
    stream.seek(0)
    if isinstance(command, str):
        prefix = f"$ {command}\n".encode("utf-8")
        head = stream.read(len(prefix))
        if head == prefix:
            return len(prefix)
        if require_dollar and not head.startswith(b"$ "):
            return 0
        nl = head.find(b"\n")
        if nl != -1:
            return nl + 1
        extra = stream.read(max(0, 65536 - len(head)))
        nl = extra.find(b"\n")
        return len(head) + nl + 1 if nl != -1 else 0
    probe = stream.read(65536)
    if require_dollar and not probe.startswith(b"$ "):
        return 0
    nl = probe.find(b"\n")
    return nl + 1 if nl != -1 else 0


def _read_output_parts(path: Path, command: str | None = None, *,
                       max_bytes: int = BASH_OUTPUT_MAX_BYTES,
                       require_dollar: bool = False) -> tuple[str, str, int, int]:
    """Read bounded head and tail chunks before UTF-8 decoding so huge files never exhaust memory.
    Returns (head_text, tail_text, omitted_bytes, body_size)."""
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        body_start = _output_body_start(stream, command, require_dollar=require_dollar)
        body_size = max(0, size - body_start)
        if body_size <= max_bytes:
            stream.seek(body_start)
            return stream.read(body_size).decode("utf-8", errors="replace"), "", 0, body_size
        half = max(max_bytes // 2, 1)
        stream.seek(body_start)
        head_raw = _trim_utf8_end(stream.read(half))
        tail_pos = max(body_start + len(head_raw), size - half)
        stream.seek(tail_pos)
        tail_raw = _trim_utf8_start(stream.read(size - tail_pos))
        omitted = max(0, size - body_start - len(head_raw) - len(tail_raw))
        return (head_raw.decode("utf-8", errors="replace"),
                tail_raw.decode("utf-8", errors="replace"), omitted, body_size)


def read_output_file(path: Path, command: str | None = None, *, max_bytes: int | None = None,
                     max_chars: int | None = None, rstrip_newlines: bool = False,
                     require_dollar: bool = False) -> str:
    """Read a bash output file with a byte cap before decoding, clipping to *max_chars* when asked."""
    # Worst-case UTF-8 is 4 bytes/char, so reading max_chars*4+32 guarantees enough chars at both ends.
    limit_bytes = (max_bytes if max_bytes is not None
                   else max(max_chars * 4 + 32, 4096) if max_chars is not None else BASH_OUTPUT_MAX_BYTES)
    try:
        head, tail, omitted, body_size = _read_output_parts(
            path, command, max_bytes=limit_bytes, require_dollar=require_dollar,
        )
    except (OSError, ValueError):
        return ""
    if omitted == 0:
        text = head.rstrip("\n") if rstrip_newlines else head
        if max_chars is not None and len(text) > max_chars:
            half = max_chars // 2
            return (text[:half] + f"\n… {len(text) - max_chars:,} characters …\n"
                    + (text[-half:] if half else ""))
        return text
    if rstrip_newlines:
        tail = tail.rstrip("\n")
    if max_chars is not None:
        half = max_chars // 2
        head_part = head[:half]
        tail_part = tail[-half:] if half else ""
        kept_bytes = len(head_part.encode("utf-8")) + len(tail_part.encode("utf-8"))
        total_omitted = max(omitted, body_size - kept_bytes)
        return f"{head_part}\n… {total_omitted:,} bytes omitted (full output: {path}) …\n{tail_part}"
    return f"{head}\n… {omitted:,} bytes omitted (full output: {path}) …\n{tail}"


def bash_output(entry: dict[str, Any], *, max_bytes: int | None = None,
                max_chars: int | None = None, rstrip_newlines: bool = False) -> str:
    """Bounded output from a command's output file, without the '$ command' line the file starts with."""
    result = entry.get("result") or {}
    raw_path = result.get("output")
    if not raw_path:
        return ""
    command = (entry.get("args") or {}).get("command")
    return read_output_file(
        Path(str(raw_path)), command if isinstance(command, str) else None,
        max_bytes=max_bytes, max_chars=max_chars, rstrip_newlines=rstrip_newlines,
    )


def bash_output_lines(path: Path, command: str | None = None, *, max_lines: int = MAX_OUTPUT_LINES,
                      max_bytes: int = BASH_OUTPUT_MAX_BYTES) -> list[str]:
    """Bounded head and tail lines of a bash output file, keeping the omitted-bytes notice when capped."""
    try:
        head, tail, omitted, body_size = _read_output_parts(path, command, max_bytes=max_bytes)
    except (OSError, ValueError):
        return []
    if omitted == 0:
        lines = head.rstrip("\n").splitlines()
        if len(lines) > max_lines:
            half = max_lines // 2
            return lines[:half] + [f"… {len(lines) - max_lines} lines …"] + (lines[-half:] if half else [])
        return lines
    half = max_lines // 2
    head_lines = head.splitlines()[:half]
    tail_lines = tail.rstrip("\n").splitlines()[-half:] if half else []
    kept_bytes = len("\n".join(head_lines).encode("utf-8")) + len("\n".join(tail_lines).encode("utf-8"))
    total_omitted = max(omitted, body_size - kept_bytes)
    return head_lines + [f"… {total_omitted:,} bytes omitted (full output: {path}) …"] + tail_lines


def stored_images(d: Path) -> list[Path]:
    folder = d / "images"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def store_image(d: Path, data: bytes) -> Path:
    folder = d / "images"
    folder.mkdir(parents=True, exist_ok=True)
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}.get(image_mime(data), ".bin")
    number = max((int(p.stem) for p in folder.iterdir() if p.stem.isdecimal()), default=0) + 1
    while True:
        path = folder / f"{number:04d}{ext}"
        try:
            with path.open("xb") as stream:
                stream.write(data)
            return path
        except FileExistsError:                         # another writer may have chosen this number meanwhile
            number += 1


# ---- HTML -------------------------------------------------------------------------------------------------------- #
CSS = """
:root { --bg:#ffffff; --fg:#1f2328; --dim:#6e7781; --card:#f6f8fa; --line:#d8dee4; --accent:#0e8a7e; --ok:#1a7f37;
  --err:#cf222e; --add:#dafbe1; --del:#ffebe9; --code:#eff1f3; --you:#eef6f5; }
@media (prefers-color-scheme: dark) { :root { --bg:#0d1117; --fg:#e6edf3; --dim:#8b949e; --card:#161b22; --line:#30363d;
  --accent:#4fd1c5; --ok:#4eba65; --err:#ff6b6b; --add:#12301d; --del:#3d1a20; --code:#1f242c; --you:#122624; } }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",
  Helvetica,Arial,sans-serif; }
main { max-width:880px; margin:0 auto; padding:40px 20px 80px; }
header h1 { font-size:24px; line-height:1.3; margin:0 0 8px; }
.meta { color:var(--dim); font-size:13px; }
.stats { display:flex; flex-wrap:wrap; gap:8px; margin:16px 0 32px; }
.stat { background:var(--card); border:1px solid var(--line); border-radius:8px; padding:6px 12px; font-size:13px; }
.stat b { display:block; font-size:16px; }
.entry { margin:18px 0; }
.you { background:var(--you); border-left:3px solid var(--accent); border-radius:6px; padding:10px 14px;
  white-space:pre-wrap; overflow-wrap:anywhere; }
.label { font-size:12px; color:var(--dim); text-transform:uppercase; letter-spacing:.04em; margin-bottom:4px; }
.reply > :first-child { margin-top:0; } .reply > :last-child { margin-bottom:0; }
.reply pre, pre.out { background:var(--code); border-radius:6px; padding:10px 12px; overflow-x:auto; font-size:13px;
  line-height:1.45; }
code { font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:.92em; }
.reply :not(pre) > code { background:var(--code); padding:1px 5px; border-radius:4px; }
.reply table { border-collapse:collapse; } .reply td, .reply th { border:1px solid var(--line); padding:4px 10px; }
details.tool { border:1px solid var(--line); border-radius:8px; background:var(--card); }
details.tool > summary { cursor:pointer; padding:8px 12px; list-style:none; display:flex; gap:8px; align-items:baseline;
  font-size:14px; }
details.tool > summary::-webkit-details-marker { display:none; }
details.tool[open] > summary { border-bottom:1px solid var(--line); }
.dot { color:var(--ok); } .bad .dot { color:var(--err); }
.name { font-weight:600; } .arg { font-family:ui-monospace,Menlo,monospace; font-size:13px; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; flex:1; min-width:0; } .side { color:var(--dim); font-size:12px; white-space:nowrap; }
details.tool .body { padding:4px 12px 12px; }
pre.out { margin:8px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; }
.diff { font-family:ui-monospace,Menlo,monospace; font-size:13px; line-height:1.45; overflow-x:auto; margin-top:8px; }
.diff div { white-space:pre; padding:0 8px; } .diff .a { background:var(--add); } .diff .d { background:var(--del); }
.diff .f { color:var(--dim); padding-top:6px; }
.note { color:var(--dim); font-size:13px; text-align:center; margin:22px 0; }
.note::before, .note::after { content:"—"; margin:0 8px; color:var(--line); }
.done { border-left:3px solid var(--ok); padding:2px 14px; }
img.att { max-width:100%; border-radius:6px; border:1px solid var(--line); margin-top:8px; display:block; }
footer { color:var(--dim); font-size:12px; margin-top:48px; text-align:center; }
"""


def _md(text: str) -> str:
    from markdown_it import MarkdownIt
    return MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").enable("strikethrough").render(text)


def _img(path: Path) -> str:
    try:
        if path.stat().st_size > IMAGE_MAX_BYTES:
            return ""
        with path.open("rb") as stream:
            data = stream.read(IMAGE_MAX_BYTES + 1)
    except OSError:
        return ""
    mime = image_mime(data)
    if not mime or len(data) > IMAGE_MAX_BYTES:
        return ""
    return f'<img class="att" alt="{html.escape(path.name)}" src="data:{mime};base64,{base64.b64encode(data).decode()}">'


def _tool(cls: str, name: str, arg: str, side: str, body: str, open_: bool = False) -> str:
    return (f'<details class="tool {cls}"{" open" if open_ else ""}><summary><span class="dot">●</span>'
            f'<span class="name">{html.escape(name)}</span><span class="arg">{html.escape(arg)}</span>'
            f'<span class="side">{html.escape(side)}</span></summary><div class="body">{body}</div></details>')


def _diff(patch: str) -> str:
    rows = []
    for line in patch.splitlines():
        if line in ("*** Begin Patch", "*** End Patch"):
            continue
        cls = "f" if line.startswith("***") or line.startswith("@@") else "a" if line.startswith("+") else \
            "d" if line.startswith("-") else ""
        rows.append(f'<div class="{cls}">{html.escape(line) or " "}</div>')
    return f'<div class="diff">{"".join(rows)}</div>'


def export_html(d: Path) -> str:
    s = session.info(d)
    meta = s.get("meta") or {}
    try:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    title = s.get("title") or d.name
    images = iter(stored_images(d))
    cwd = Path(str(s.get("cwd") or "/"))

    def rel(path: str) -> str:
        p = Path(path)
        return str(p.relative_to(cwd)) if p.is_absolute() and p.is_relative_to(cwd) else path

    out: list[str] = []
    for e in timeline(d):
        k = e["kind"]
        if k == "user":
            pics = "".join(_img(p) for p in [next(images, None) for _ in range(e["images"])] if p)
            label = "You" + (" · sent while the model worked" if e.get("queued") else "")
            out.append(f'<div class="entry"><div class="label">{label}</div><div class="you">{html.escape(e["text"])}'
                       f'</div>{pics}</div>')
        elif k == "shared":
            out.append(f'<div class="entry"><div class="label">You · shared output</div><pre class="out">'
                       f'{html.escape(e["text"])}</pre></div>')
        elif k == "assistant":
            out.append(f'<div class="entry reply">{_md(e["text"])}</div>')
        elif k == "bash":
            r = e.get("result") or {}
            command = str(e["args"].get("command") or e["args"].get("_truncated") or "")    # _truncated: unreadable
            ok = r.get("exit_code") == 0 and not r.get("killed")
            side = ("killed (timeout)" if r.get("killed") else f"exit {r.get('exit_code')}") + (
                f" · {r.get('duration_s')}s" if r.get("duration_s") is not None else "") if r else "interrupted"
            raw_path = r.get("output")
            cmd_raw = e["args"].get("command")
            lines = (bash_output_lines(Path(str(raw_path)), cmd_raw if isinstance(cmd_raw, str) else None,
                                       max_lines=MAX_OUTPUT_LINES) if raw_path else [])
            body = (f'<pre class="out"><code>$ {html.escape(command)}</code></pre>'
                    + (f'<pre class="out">{html.escape(chr(10).join(lines))}</pre>' if lines else ""))
            out.append('<div class="entry">' + _tool("" if ok else "bad", "Bash", command.splitlines()[0] if command else "",
                                                     side, body) + "</div>")
        elif k == "apply_patch":
            r = e.get("result") or {}
            patch = str(e["args"].get("patch") or e["args"].get("_truncated") or "")
            files = r.get("files") or [ln.split(":", 1)[1].strip() for ln in patch.splitlines()
                                        if ln.startswith(("*** Update File:", "*** Add File:", "*** Delete File:"))]
            adds = sum(1 for ln in patch.splitlines() if ln.startswith("+"))
            dels = sum(1 for ln in patch.splitlines() if ln.startswith("-"))
            ok = r.get("ok", True) is not False
            body = _diff(patch) + ("" if ok else f'<pre class="out">{html.escape(str(r.get("error", "")))}</pre>')
            out.append('<div class="entry">' + _tool("" if ok else "bad", "Edit", ", ".join(rel(f) for f in files),
                                                     f"+{adds} −{dels}",
                                                     body) + "</div>")
        elif k == "view_image":
            r = e.get("result") or {}
            path = Path(str(r.get("path") or e["args"].get("path") or ""))
            ok = r.get("ok", True) is not False
            out.append('<div class="entry">' + _tool("" if ok else "bad", "View", rel(str(path)), "", _img(path) if ok else "")
                       + "</div>")
        elif k == "finish":
            cut = '<p class="note">… the rest of this reply was not kept in the log</p>' if e.get("partial") else ""
            out.append(f'<div class="entry done reply">{_md(e["summary"])}{cut}</div>')
        elif k == "edit" and e.get("viewed"):
            from freehand.ui import viewed_note
            out.append('<div class="entry">' + _tool("", "View", viewed_note(e["viewed"]), "", "") + "</div>")
        elif k == "edit":
            who = "You edited the context" if e["you"] else "The model edited its context"
            from freehand.ui import edit_note
            out.append(f'<div class="note">✂ {who}: {html.escape(edit_note(e))}</div>')
        elif k in ("compaction", "compaction_failed"):
            from freehand.ui import compaction_note
            out.append(f'<div class="note">{html.escape(compaction_note(e))}</div>')
        elif k == "interrupt":
            out.append('<div class="note">Interrupted</div>')
        elif k == "refusal":
            out.append('<div class="note">The model declined to continue</div>')
    stats = []
    if meta:
        inp = int(meta.get("input_tokens") or 0)
        cached = f"{100 * int(meta.get('cached_tokens') or 0) / inp:.0f}%" if inp else "–"
        cost = (("≈" if meta.get("auth") == "chatgpt" else "") + f"${float(meta.get('cost_usd') or 0):.2f}"
                if meta.get("cost_known", True) else "unknown")
        stats = [("Model calls", str(meta.get("model_calls", 0))), ("Tool calls", str(meta.get("tool_calls", 0))),
                 ("Input tokens", f"{inp:,}"), ("Cached", cached), ("Output tokens", f"{int(meta.get('output_tokens') or 0):,}"),
                 ("Cost at API prices" if meta.get("auth") == "chatgpt" else "Cost", cost),
                 ("Context edits", str(meta.get("transcript_edits", 0)))]
    started = str(s.get("created") or "").replace("T", " ")[:16]
    head = (f'<header><h1>{html.escape(title)}</h1><div class="meta">{html.escape(str(cfg.get("model") or ""))} · '
            f'{html.escape(str(cfg.get("reasoning_effort") or ""))} · {html.escape(str(s.get("cwd") or ""))} · '
            f'started {html.escape(str(started))}</div></header>'
            + '<div class="stats">' + "".join(f'<div class="stat"><b>{html.escape(v)}</b>{html.escape(k)}</div>'
                                              for k, v in stats) + "</div>")
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{html.escape(title)} · Freehand</title><style>{CSS}</style></head><body><main>{head}"
            + "\n".join(out)
            + f"<footer>Exported from Freehand {__version__} on {time.strftime('%Y-%m-%d %H:%M')} · session "
              f"{html.escape(d.name)}</footer></main></body></html>\n")
