"""Withdrawing a queued follow-up must preserve messages with identical text and their images."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from freehand import session
import test_server as api

client = api.client


def test_withdraw_a_deferred_message_by_id_keeps_its_identical_neighbor(client):
    session.set_trust(client.hub.cwd, True)
    sid = client.request("/api/sessions", {})[1]["id"]
    c = client.hub.controller(sid)
    c.busy = True
    first, second = b"first picture", b"second picture"
    try:
        c.send("same", [("first.png", first)], mode="queue")
        c.send("same", [("second.png", second)], mode="queue")
        queued = c.state()["queued_messages"]
        folder = c.dir / ".state" / "queue" / "images"
        a, b = [folder / entry["images"][0]["picture"] for entry in queued]
        assert a.read_bytes() == first and b.read_bytes() == second
        status, data = client.request(f"/api/sessions/{sid}/unqueue", {"queue_id": queued[0]["id"]})
        assert status == 200, data
        assert not a.exists() and b.read_bytes() == second
        assert c.deferred == [("same", [("second.png", second)])]
        assert c.state()["queued_messages"] == [queued[1]]
        assert c.queued == ["same"]
        assert client.request(f"/api/sessions/{sid}/unqueue", {"queue_id": queued[1]["id"]})[0] == 200
        assert c.deferred == [] and c.waiting == [] and c.queued == []
        assert not b.exists()
        c.send("same", [("next.png", first)], mode="steer")
        entry, = c.waiting
        picture = folder / entry["images"][0]["picture"]
        assert picture not in (a, b) and picture.read_bytes() == first
        c.unqueue("same", entry["id"])
        assert not picture.exists()
    finally:
        c.busy = False


def test_failed_second_image_keeps_only_the_previous_messages_preview(client, monkeypatch):
    session.set_trust(client.hub.cwd, True)
    sid = client.request("/api/sessions", {})[1]["id"]
    c = client.hub.controller(sid)
    c.busy = True
    folder = c.dir / ".state" / "queue" / "images"
    try:
        c.send("same", [("ok.png", b"keep")], mode="queue")
        original, = c.waiting
        keep = folder / original["images"][0]["picture"]
        open_file = Path.open

        @contextmanager
        def fail_on_close(stream):
            with stream:
                yield stream
                raise OSError("disk full")

        def fail_second(path, *args, **kwargs):
            stream = open_file(path, *args, **kwargs)
            if path.parent == folder and len(list(folder.iterdir())) == 3:
                return fail_on_close(stream)
            return stream

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", fail_second)
            with pytest.raises(OSError, match="disk full"):
                c.send("same", [("a.png", b"one"), ("b.png", b"two")], mode="queue")
        assert c.waiting == [original] and c.queued == ["same"]
        assert list(folder.iterdir()) == [keep] and keep.read_bytes() == b"keep"
    finally:
        c.busy = False
