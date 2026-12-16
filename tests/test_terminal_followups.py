"""Terminal follow-ups must wait for their own turn rather than steering the current response."""

from __future__ import annotations

import io
import json
import threading
from unittest.mock import patch

import pytest
from rich.console import Console

from fakes import FakeResponses, say
from freehand import session, ui
from repl_driver import Driver, wait_until


def make(tmp_path):
    d = session.create(tmp_path, interactive=True, overrides={"auth": "none", "model": "fake"})
    return ui.Interactive(d, tmp_path, console=Console(file=io.StringIO(), width=110))


def test_one_shot_followups_do_not_change_default_steering(tmp_path):
    a = make(tmp_path)
    q = []
    go = threading.Event()
    inbox = []

    def send(t, images):
        q.append(t)
        go.wait(4)
        inbox.extend(a.agent.take_inbox())
        return True

    with patch.object(a, "send", send):
        a.handle("first")
        a.handle("/queue second")
        a.handle("immediate")
        a.handle("/queue third")
        a.handle("/queue --list")
        assert len(a.followups) == 2
        go.set()
        a.worker.join(5)
    assert (
        q == ["first", "second", "third"]
        and inbox == ["immediate"]
        and a.turns_started == 3
        and not a.followups
        and not a.busy
    )


def test_off_and_clear_preserve_already_steered_messages(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.handle("/queue --on")
    a.handle("duplicate")
    a.handle("duplicate")
    a.handle("/queue --off")
    a.handle("duplicate")
    assert a.take_back() == "/queue duplicate" and len(a.followups) == 1
    a.handle("/queue --clear")
    assert a.take_back() == "duplicate" and not a.followups and not a.queued


@pytest.mark.parametrize("cancel", [True, False])
def test_interruption_or_failure_returns_unsent_prompts(tmp_path, cancel):
    a = make(tmp_path)
    q = []
    go = threading.Event()

    def send(t, images):
        q.append(t)
        go.wait(4)
        return cancel

    with patch.object(a, "send", send):
        a.handle("first")
        a.handle("/queue second")
        a.handle("/queue third")
        if cancel:
            a.interrupt()
        go.set()
        a.worker.join(5)
    assert q == ["first"] and "second" in a.prefill and "third" in a.prefill and not a.followups and not a.busy


def test_followup_text_is_not_a_local_command(tmp_path):
    a = make(tmp_path)
    with patch.object(a, "start_turn") as st:
        a.handle("/queue !echo no")
        st.assert_called_once_with("!echo no", [])
    a.busy = True
    a.handle("/queue /quit")
    assert a.followups[0][1] == "/quit"


def test_image_survives_queue_and_withdrawal(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.images[1] = ("example.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    a.handle("/queue [Image #1]")
    assert a.followups[0][2] == [a.images[1]]
    assert a.take_back() == "/queue [Image #1]"
    assert not a.followups


def test_rejected_image_returns_the_unsent_draft(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.images[1] = ("broken.png", b"not an image")
    a.handle("/queue check [Image #1]")
    assert a.prefill == "/queue check [Image #1]"
    assert not a.followups and not a.queued


def test_escape_literal_queue_options(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.handle("/queue -- --clear")
    assert a.take_back() == "/queue -- --clear"


def test_withdraw_newest_first_after_disabling_queue(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.handle("/queue --on")
    a.handle("one")
    a.handle("two")
    a.handle("/queue --off")
    assert a.take_back() == "/queue two" and a.take_back() == "/queue one" and a.take_back() is None


def test_bare_queue_activates_from_terminal(tmp_path):
    srv = FakeResponses([[say("done")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("auto_title", False)
        d = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            d.send("/queue\r")
            wait_until(lambda: "Queue mode" in d.out, timeout=3, what="queue status")
            assert d.app.queue_mode, "Bare /queue left Enter in steering mode"
            assert not d.app.followups and not srv.requests
            d.send("/queue\r")
            wait_until(lambda: d.out.count("Queue mode on") >= 2, timeout=3, what="idempotent queue")
            d.turn("next prompt")
            assert d.app.queue_mode and len(srv.requests) == 1
            assert "next prompt" in json.dumps(srv.requests[0])
            d.send("/queue --off\r")
            wait_until(lambda: not d.app.queue_mode, timeout=3, what="steering restored")
            d.send("/queue --list\r")
            wait_until(lambda: d.out.count("Queue mode off") >= 2, timeout=3, what="read-only list")
            assert not d.app.queue_mode and len(srv.requests) == 1
        finally:
            d.quit()
    finally:
        srv.close()


def test_enter_queues_while_busy_and_up_withdraws(tmp_path):
    release = threading.Event()

    def first(body):
        release.wait(10)
        return [say("finished first")]

    srv = FakeResponses([first, [say("finished second")], [say("finished third")]])
    try:
        session.save_setting("api_base", srv.url)
        session.save_setting("auto_title", False)
        d = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            d.send("first task\r")
            wait_until(lambda: len(srv.requests) == 1, timeout=5, what="first request")
            d.send("/queue\r")
            wait_until(lambda: d.app.queue_mode, timeout=3, what="queue on")
            d.send("next task A\rnext task B\r")
            wait_until(lambda: len(d.app.followups) == 2, timeout=3, what="two pending prompts")
            assert not d.app.queued and len(srv.requests) == 1
            d.send("\x1b[A")
            wait_until(lambda: d.app.prompt.buffer.text == "/queue next task B", timeout=3, what="draft")
            d.send("\r")
            wait_until(lambda: len(d.app.followups) == 2, timeout=3, what="restored follow-up")
            release.set()
            d.wait_idle()
            assert d.app.turns_started == 3 and len(srv.requests) == 3 and d.app.queue_mode
            assert "next task A" in json.dumps(srv.requests[1])
            assert "next task B" not in json.dumps(srv.requests[1])
            assert "next task B" in json.dumps(srv.requests[2])
            assert len(d.app.snaps.entries()) == 3
        finally:
            release.set()
            d.quit()
    finally:
        srv.close()


def test_manage_turns_by_position_keeps_literal_text_and_steering(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.handle('steer')
    for text in ['first', 'second', 'third']:
        a.handle('/queue ' + text)
    a.handle('/queue --edit 2 /quit')
    a.handle('/queue --delete 1')
    a.handle('/queue --next 2')
    for invalid in ['--edit', '--delete 0', '--next 9', '--delete 2 more']:
        a.handle('/queue ' + invalid)
    assert [row[:2] for row in a.followups] == [('third', 'third'), ('/quit', '/quit')]
    assert a.agent.take_inbox() == ['steer']


def test_picker_cannot_delete_an_identical_successor(tmp_path):
    a = make(tmp_path)
    a.busy = True
    a.handle('/queue same')
    a.handle('/queue same')
    second = a.followups[1]

    def pick(*args, **kwargs):
        a.followups.pop(0)
        return 'delete', 0

    with patch.object(a, 'select', pick):
        a.handle('/queue --manage')
    assert len(a.followups) == 1 and a.followups[0] is second


def test_queue_turn_waits_during_edit(tmp_path):
    a = make(tmp_path)
    release = threading.Event()
    sent = []

    def send(text, images):
        sent.append(text)
        if len(sent) == 1:
            assert release.wait(5)
        return True

    def editing(*args, **kwargs):
        release.set()
        assert a.editing is a.followups[0]
        return 'changed\nsecond line'

    with patch.object(a, 'send', send), patch.object(a, 'ask', editing):
        a.handle('first')
        a.handle('/queue original')
        a.handle('/queue last')
        a.handle('/queue --edit 1')
        a.worker.join(5)
    assert not a.busy and sent == ['first', 'changed\nsecond line', 'last']


def test_alt_q_keeps_composer_and_edits_in_place(tmp_path):
    srv = FakeResponses([])
    try:
        session.save_setting('api_base', srv.url)
        d = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            d.app.followups = [(s, s, [], []) for s in ('first', 'last')]
            d.send('other text\x1bq')
            wait_until(lambda: d.app.asking == 'Queued turns', timeout=5, what='queue picker')
            d.send('\r')
            wait_until(lambda: d.app.asking == 'Edit turn 1', timeout=5, what='edit dialog')
            d.send(' edited\r')
            wait_until(lambda: d.app.followups[0][0] == 'first edited', timeout=5, what='edited turn')
            wait_until(lambda: d.app.prompt.app.is_running, timeout=5, what='input after edit')
            assert d.app.prompt.buffer.text == 'other text'
            d.send('\x1bq')
            wait_until(lambda: d.app.asking == 'Queued turns', timeout=5, what='reopen queue')
            d.send('\x04')
            wait_until(lambda: len(d.app.followups) == 1, timeout=5, what='delete')
            assert d.app.followups[0][0] == 'last' and not srv.requests
        finally:
            d.send('\x03')
            d.quit()
    finally:
        srv.close()
