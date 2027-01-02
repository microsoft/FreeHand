"""Offline regression tests for the shared sidebar and quick-switcher search."""
import contextlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_server import Client
from freehand import server, session
from freehand.session_search import _stamp


def conversation(folder, title, asked=1, interactive=True):
    d = session.create(folder, interactive=interactive)
    session.set_title(d, title)
    (d / "messages.json").write_text(json.dumps([{"time": asked}]))
    log = d / "log" / "journal.jsonl"
    log.parent.mkdir(exist_ok=True)
    return log


def append(log, *entries):
    with log.open("a", encoding="utf-8") as out:
        for e in entries:
            out.write(json.dumps(e, ensure_ascii=False) + "\n")


def test_search_rebuilds_stale_projection_when_version_bumps(tmp_path):
    log = conversation(tmp_path, "Notes")
    append(log, {"kind": "user", "text": "<context>\n<environment>x</environment>\n</context>\nneedle"})
    hub = server.Hub(tmp_path)
    needle = "needle"
    assert hub.search(needle)
    with contextlib.closing(sqlite3.connect(hub.search_index.path)) as db:
        sid = log.parents[1].name
        stamp = json.dumps(_stamp(str(log)))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('projection', ?)", ("1",))
        db.execute("INSERT OR REPLACE INTO journals VALUES (?, ?)", (sid, stamp))
        db.execute("DELETE FROM messages WHERE sid=?", (sid,))
        db.execute("INSERT INTO messages VALUES (?, ?, ?)", (sid, "wrong", b"wrong"))
    assert hub.search(needle)[0]["line"] == needle


def test_search_reuses_unchanged_history_across_queries_and_restarts(tmp_path, monkeypatch):
    log = conversation(tmp_path, "Meeting")
    append(log, {"kind": "user", "text": "Screen Recording 视频摘要"})
    hub = server.Hub(tmp_path)
    assert hub.search("record")[0]["line"] == "Screen Recording 视频摘要"
    opened = []
    original = Path.open

    def observe(path, *args, **kwargs):
        if path.name == "journal.jsonl":
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    assert hub.search("视频摘")[0]["title"] == "Meeting"
    assert server.Hub(tmp_path).search("CORD")[0]["title"] == "Meeting"
    assert not opened


def test_search_api_distinguishes_queries_with_the_same_200_character_prefix(tmp_path):
    prefix = "0123456789" * 20
    for suffix in ("A", "B"):
        log = conversation(tmp_path, "Report " + suffix)
        append(log, {"kind": "user", "text": prefix + suffix})

    with contextlib.closing(Client(tmp_path)) as client:
        for suffix, expected in (("", {"Report A", "Report B"}), ("A", {"Report A"}), ("Z", set())):
            status, result = client.request("/api/search?q=" + prefix + suffix)
            assert status == 200
            assert {hit["title"] for hit in result["hits"]} == expected


def test_search_preview_keeps_the_full_match_for_highlighting(tmp_path):
    log = conversation(tmp_path, "Build notes")
    reference = "Abc123" * 33 + "XY"
    append(log, {"kind": "user", "text": "Ref: " + reference + " extra text"})
    hub = server.Hub(tmp_path)
    for length, expected in ((62, 80), (80, 80), (81, 81), (114, 114), (200, 200)):
        hit = hub.search(reference[:length].lower())[0]
        assert hit["line"] == "Ref: " + reference[:expected]


def test_search_does_not_replay_tools_or_read_noninteractive_transcripts(tmp_path, monkeypatch):
    other = conversation(tmp_path, "", interactive=False)
    append(other, {"kind": "user", "text": "hidden"})
    log = conversation(tmp_path, "Project notes")
    append(log, {"kind": "user", "text": "<context>\n<environment>hidden</environment>\n</context>\nvisible"},
           {"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "hidden"})},
           {"kind": "tool_result", "tool": "bash", "text": "hidden"},
           {"kind": "reasoning", "text": "hidden"}, {"kind": "user", "context_only": True, "text": "hidden"})

    def unexpected(*_):
        raise AssertionError("Search should not reconstruct a tool call or a noninteractive title")

    monkeypatch.setattr(session, "first_user_text", unexpected)
    monkeypatch.setattr(server.export, "_args", unexpected)
    hub = server.Hub(tmp_path)
    assert not hub.search("hidden")
    assert hub.search("visible")[0]["line"] == "visible"


def test_append_reads_only_the_tail_then_rewind_removes_the_right_turn(tmp_path, monkeypatch):
    log = conversation(tmp_path, "Meeting")
    append(log, {"kind": "user", "text": "First question"}, {"kind": "assistant", "text": "First answer"})
    hub = server.Hub(tmp_path)
    assert hub.search("first")[0]["line"] == "First question"
    append(log, {"kind": "user", "text": "Discard this"}, {"kind": "assistant", "text": "Obsolete"})
    seen = []
    kind = server.export.journal_kind
    monkeypatch.setattr(server.export, "journal_kind", lambda raw: seen.append(raw) or kind(raw))
    assert hub.search("discard") and hub.search("obsolete")
    assert len(seen) == 2
    append(log, {"kind": "rewind", "users": 1}, {"kind": "user", "text": "Replacement"})
    assert not hub.search("discard") and not hub.search("obsolete")
    assert hub.search("first answer") and hub.search("replacement")
    with log.open("ab") as out:
        out.write(b'{"kind":"assistant","text":"unfinished')
    assert not hub.search("unfinished")
    with log.open("ab") as out:
        out.write(b' reply"}\n')
    assert hub.search("unfinished reply")
    log.write_text('{"kind":"user","text":"Restarted"}\n')
    assert hub.search("restarted") and not hub.search("first answer")


def test_search_tracks_metadata_order_limit_and_deletion(tmp_path):
    log = conversation(tmp_path, "Meeting")
    d = log.parents[1]
    append(log, {"kind": "user", "text": "Screen Recording"})
    hub = server.Hub(tmp_path)
    assert hub.search("record")[0]["line"]
    session.set_title(d, "My recording")
    append(conversation(tmp_path, "Second", asked=2), {"kind": "assistant", "text": "recorded"})
    assert [s["title"] for s in hub.search("record", limit=1)] == ["Second"]
    (d / "messages.json").write_text(json.dumps([{"time": 3}]))
    hits = hub.search("record")
    assert [(h["title"], h["line"]) for h in hits] == [("My recording", ""), ("Second", "recorded")]
    session.trash(d)
    assert not hub.search("screen recording")
    with contextlib.closing(sqlite3.connect(hub.search_index.path)) as db:
        assert db.execute("SELECT body FROM messages").fetchall() == [("recorded",)]


def test_search_recovers_from_corrupt_or_unwritable_cache(tmp_path):
    log = conversation(tmp_path, "Notes")
    append(log, {"kind": "assistant", "text": "中文 100%_done"})
    hub = server.Hub(tmp_path)
    path = hub.search_index.path
    path.write_bytes(b"not a database")
    assert hub.search("%_done")
    assert hub.search("中文")
    assert path.read_bytes().startswith(b"SQLite format")
    hub.search_index.path = tmp_path / "missing" / "cache"
    assert hub.search("文") and not hub.search("%done")


def test_concurrent_searches_share_a_build_and_skip_cancelled_work(tmp_path, monkeypatch):
    log = conversation(tmp_path, "Notes")
    append(log, {"kind": "user", "text": "original text"})
    hub = server.Hub(tmp_path)
    calls = []
    timeline = server.export.timeline

    def count(*args):
        calls.append(1)
        return timeline(*args)

    monkeypatch.setattr(server.export, "timeline", count)
    assert hub.search_index.lookup("stale", cancelled=lambda: True) == ([], {})
    assert not calls
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(hub.search, ["original", "text", "other"]))
    assert list(map(len, results)) == [1, 1, 0] and len(calls) == 1
