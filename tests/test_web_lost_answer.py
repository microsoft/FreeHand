"""A connection that drops right after Enter: the message goes once, and comes back only if it never arrived."""
from __future__ import annotations

import json
import socket
import threading

import pytest

import browser_ui as ui
from fakes import FakeResponses, say
from freehand import session
from repl_driver import wait_until
import test_server as api
import test_web_e2e as e2e

client = api.client
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


class Line:
    """The connection between page and service: *lose* takes a POST but never answers it, *down* is an outage."""

    def __init__(self, httpd):
        self.lose, self.down, self.streams = "", False, []
        handler = httpd.RequestHandlerClass
        for name in ("do_GET", "do_POST"):
            setattr(handler, name, self.through(getattr(handler, name)))

    def through(self, real):
        def request(handler):
            if self.down:
                return self.cut(handler)
            if "/events" in handler.path:
                self.streams.append(handler)
            if self.lose and handler.path.endswith(self.lose):
                handler.json = lambda *args, **kwargs: self.cut(handler)
            return real(handler)
        return request

    @staticmethod
    def cut(handler):
        handler.close_connection = True
        try:
            handler.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def drop(self):
        self.down = True
        for handler in self.streams:
            self.cut(handler)
        self.streams.clear()


class Chat:
    def __init__(self, tmp_path, page):
        self.page, self.replies = page, threading.Event()
        self.replies.set()
        self.srv = FakeResponses([self.reply] * 20)
        self.httpd = e2e._serve_page(tmp_path, self.srv, page)
        self.line = Line(self.httpd)

    def reply(self, body):
        self.replies.wait(20)
        return [say("Done.")]

    def type(self, text, picture=False):
        self.page.eval("input.focus()")
        self.page.call("Input.insertText", {"text": text})
        if picture:
            self.page.eval(f"attach([new File([Uint8Array.from(atob('{PNG}'), c => c.charCodeAt(0))], 'shot.png', "
                           "{type: 'image/png'})])")
            self.page.wait_for("view.images.length === 1 && !attachmentReads.length")

    def send(self, text, picture=False, modifiers=0):
        self.type(text, picture)
        ui.key(self.page, "Enter", modifiers)

    def sent(self, text):
        """How often the person said it, in the conversation and in its waiting list."""
        return self.page.eval(f"""[...log.querySelectorAll('.you')]
            .filter(n => n.innerText.includes({json.dumps(text)}))
            .length + view.waiting.filter(n => n.dataset.text === {json.dumps(text)}).length""")

    def composer(self):
        return self.page.eval("[input.value, view.images.length]")

    def settled(self):
        self.page.wait_for("!view.sending && !Object.keys(unsure).length && view.stream?.readyState === 1")

    def back(self):
        self.line.down = False
        self.page.wait_for("view.stream?.readyState === 1 && !view.reconnecting", timeout=30)


@pytest.fixture()
def chat(tmp_path, isolated_home, chrome_binary):
    page = e2e.CDPPage(chrome_binary)
    chat = Chat(tmp_path, page)
    try:
        chat.send("Hello")
        page.wait_for("view.state && !view.state.busy && !view.sending && log.querySelectorAll('.say').length === 1")
        yield chat
        assert not page.exceptions
    finally:
        chat.replies.set()
        chat.line.down = False
        page.close()
        chat.httpd.shutdown()
        chat.httpd.server_close()
        chat.srv.close()


@pytest.mark.parametrize("how", ["idle", "steer", "queue"])
def test_a_lost_answer_sends_the_message_once_and_leaves_the_input_empty(chat, how):
    if how != "idle":
        chat.replies.clear()
        chat.send("Work")
        chat.page.wait_for("view.state.busy && !view.sending")
    chat.line.lose = "/message"
    chat.send("Pay the invoice", picture=True, modifiers=2 if how == "queue" else 0)
    chat.settled()
    chat.line.lose = ""
    assert chat.composer() == ["", 0] and chat.sent("Pay the invoice") == 1
    chat.replies.set()
    chat.page.wait_for("!view.state.busy && !view.waiting.length")
    assert chat.sent("Pay the invoice") == 1
    asked = json.dumps(chat.srv.requests[-1]["input"])
    assert asked.count("Pay the invoice") == 1 and asked.count("data:image/png") == 1
    # The same words on purpose are another message.
    chat.send("Pay the invoice")
    chat.page.wait_for("!view.state.busy && !view.sending && log.querySelectorAll('.you').length > 2")
    assert chat.sent("Pay the invoice") == 2


def test_a_first_message_whose_answer_is_lost_goes_once(chat):
    chat.page.eval("clearSession()")
    chat.line.lose = "/message"
    chat.send("A new chat", picture=True)
    chat.page.wait_for("view.session && view.state && !view.state.busy && log.querySelector('.say')")
    chat.settled()
    assert chat.composer() == ["", 0] and chat.sent("A new chat") == 1


def test_a_message_that_never_arrived_comes_back_and_goes_once_on_the_next_enter(chat):
    chat.line.drop()
    chat.send("Pay the invoice", picture=True)
    chat.page.wait_for("!view.sending")
    assert chat.composer() == ["Pay the invoice", 1]
    chat.back()
    chat.settled()
    assert chat.composer() == ["Pay the invoice", 1] and not chat.sent("Pay the invoice")
    ui.key(chat.page, "Enter")
    chat.page.wait_for("!view.state.busy && !view.sending && log.querySelectorAll('.you').length === 2")
    assert chat.composer() == ["", 0] and chat.sent("Pay the invoice") == 1


@pytest.mark.parametrize("meanwhile", ["nothing", "enter", "types on", "edits", "other chat", "reload"])
def test_a_long_outage_right_after_the_message_arrived(chat, meanwhile):
    page, sid = chat.page, chat.page.eval("view.session")
    if meanwhile == "other chat":
        page.eval("clearSession()")
        chat.send("Other")
        page.wait_for("view.state && !view.state.busy && !view.sending && log.querySelector('.say')")
        other = page.eval("view.session")
        page.eval(f"openSession('{sid}')")
    chat.line.lose = "/message"
    page.eval("window.realApi = api; api = async (path, body, ...rest) => { "
              "if (path.endsWith('/fate')) await window.outage; return realApi(path, body, ...rest); }; "
              "window.outage = new Promise(done => { window.startOutage = done; }); true")
    chat.send("Pay the invoice", picture=True)
    hub = chat.httpd.RequestHandlerClass.hub
    wait_until(lambda: len(chat.srv.requests) == (3 if meanwhile == "other chat" else 2), what="the message")
    chat.line.drop()
    page.eval("startOutage(); true")
    page.wait_for("!view.sending")
    assert chat.composer() == ["Pay the invoice", 1]  # nobody can say yet, so nothing typed is at risk
    rest = ["", 0]
    if meanwhile == "enter":
        ui.key(page, "Enter")
        page.wait_for("!view.sending && $('notice').innerText.includes('What you typed is kept')")
        assert chat.composer() == ["Pay the invoice", 1]
    elif meanwhile in ("types on", "edits"):
        text = "Pay the invoice\n\nand file it" if meanwhile == "types on" else "Pay the other invoice"
        page.eval(f"setInput({json.dumps(text)}); grow()")
        rest = ["and file it", 0] if meanwhile == "types on" else [text, 1]
    chat.line.lose = ""
    if meanwhile == "other chat":
        page.eval(f"void openSession('{other}').catch(() => {{}})")
        chat.line.down = False
        page.eval(f"openSession('{other}')")
        page.eval(f"openSession('{sid}')")
    elif meanwhile == "reload":
        chat.line.down = False
        page.eval("saveDrafts(); freehandStorage.flush()")
        page.call("Page.reload")
        page.wait_for("!window.realApi && typeof view !== 'undefined' && view.session && view.stream?.readyState === 1")
    else:
        chat.back()
    chat.settled()
    page.wait_for("!view.state.busy")
    assert chat.composer() == rest and chat.sent("Pay the invoice") == 1
    assert sum("Pay the invoice" in json.dumps(r["input"]) for r in chat.srv.requests) == 1
    assert hub.controller(sid).asked_count() == 2


def test_a_shell_command_whose_answer_is_lost_runs_once(chat, tmp_path):
    chat.line.lose = "/shell"
    chat.send("!echo ran >> ran.txt")
    chat.page.wait_for("!view.sending && !$('input').value && log.innerText.includes('ran.txt')")
    wait_until(lambda: (tmp_path / "ran.txt").exists(), what="the command")
    chat.page.eval("new Promise(done => setTimeout(() => done(true), 500))")
    assert (tmp_path / "ran.txt").read_text().split() == ["ran"] and chat.composer() == ["", 0]


def test_the_service_takes_each_id_once_and_refuses_one_that_went_back(client, tmp_path, monkeypatch):
    hold = threading.Event()
    srv = FakeResponses([[say("one")], [say("two")], [say("three")], [say("four")]], hold=hold)
    session.save_setting("api_base", srv.url)
    session.set_trust(tmp_path, True)
    sid = client.request("/api/sessions", {"cwd": str(tmp_path)})[1]["id"]
    at, c = f"/api/sessions/{sid}", client.hub.controller(sid)
    image = [{"name": "shot.png", "data": PNG}]

    def post(key, text, mode="steer", images=()):
        return client.request(at + "/message", {"id": key, "text": text, "mode": mode, "images": list(images)})

    def idle():
        wait_until(lambda: not c.busy, what="the turns")

    try:
        assert post("a", "same") == post("a", "same") == (200, {"result": "started"})
        assert post("b", "same", "queue", image) == post("b", "same", "queue", image) == (200, {"result": "queued"})
        assert [entry["text"] for entry in c.waiting] == ["same"]
        hold.set()
        idle()
        assert c.asked_count() == 2 and len(srv.requests) == 2
        assert client.request(at + "/fate", {"id": "b"}) == (200, {"result": "queued"})
        # Asked before it arrived: it is the person's again, and the copy still on its way is too late.
        assert client.request(at + "/fate", {"id": "c"}) == (200, {"result": ""})
        assert post("c", "late")[0] == 409
        assert post("d", "late") == (200, {"result": "started"})
        idle()
        # A refused message leaves no receipt: the next try with it is a first one.
        assert post("e", "", images=[])[0] == 409
        assert client.request(at + "/message", {"text": "a page without ids"})[1] == {"result": "started"}
        idle()
        assert c.asked_count() == 4
        # The receipts outlive a conversation that leaves the idle cache, and do not pile up.
        c.closed = True
        del client.hub.controllers[sid]
        assert client.request(at + "/fate", {"id": "d"}) == (200, {"result": "started"})
        monkeypatch.setattr("freehand.control.RECEIPTS_MAX", 2)
        for key in "xyz":
            client.request(at + "/fate", {"id": key})
        assert list(client.hub.receipts) == ["y", "z"]
    finally:
        hold.set()
        idle()
        srv.close()
