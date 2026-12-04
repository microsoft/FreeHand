"""A model picked on the new-session page, then the default connection changes elsewhere (another window, `freehand
login`, the TUI): the first message is held, not sent to the new default with that connection's own model.

The chip promises the pick "For the session your message starts", but this page learns of the new default only on
its overview poll, which can be ~20 s away. A message sent meanwhile must not create the session on the new default
and silently drop the pick: the composer keeps the text and a notice names the new default connection and the model
the message would use there. Real composer send, real Enter, against two local FakeChat services that answer 400 for
a model they do not serve (as api.deepseek.com does in issue #41)."""
from __future__ import annotations

import json
import time

import pytest

from fake_providers import FakeChat
from freehand import ui
import test_connections as connections
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page
INPUT = "document.getElementById('input').value"
NOTICE = "document.querySelector('#notice span')?.textContent || ''"
LISTS = {"A": ["a-default", "a-only", "shared"], "B": ["b-default", "b-only", "shared"]}


def fake(name):
    def answer(body):
        if body["model"] in LISTS[name]:
            return {"content": f"answer from {name}"}
        return ("error", 400, {"error": {"message": f"{name} does not serve {body['model']}"}})
    return FakeChat([answer] * 4)


def services(client, monkeypatch):
    srv_a, srv_b = fake("A"), fake("B")
    base_a, base_b = srv_a.url + "/v1", srv_b.url + "/v1"
    a = connections.add(client, "A", {"provider": "openai-chat", "api_base": base_a, "model": "a-default",
                                      "auth": "none"}, default=True)
    b = connections.add(client, "B", {"provider": "openai-chat", "api_base": base_b, "model": "b-default",
                                      "auth": "none"})
    lists = {base_a: LISTS["A"], base_b: LISTS["B"]}
    monkeypatch.setattr(ui, "models_now", lambda cfg: list(lists.get(cfg.get("api_base"), [])))
    return (a, srv_a), (b, srv_b)


def pick(page, model):
    page.eval("closeMenus(); pickModelAndEffort()")
    page.wait_for("!view.modelsLoading && document.querySelectorAll('.model-list button').length > 0")
    page.eval(f"[...document.querySelectorAll('.model-list button')]"
              f".find(b => b.title === {json.dumps(model)}).click()")
    page.wait_for(f"modelNow() === {json.dumps(model)} && !document.querySelector('.pop.models')")


def sent_models(srv_a, srv_b):
    return {"A": [r["model"] for r in srv_a.requests], "B": [r["model"] for r in srv_b.requests]}


@pytest.mark.parametrize("picked", ["shared", "a-only"])
def test_pick_after_default_changed_elsewhere_holds_the_first_message(client, chrome_page, monkeypatch, picked):
    page = chrome_page
    (a, srv_a), (b, srv_b) = services(client, monkeypatch)
    try:
        start(page, client, wb.create(client))
        page.eval("newConversation()")
        page.wait_for("!view.session && Boolean(view.overview)")
        pick(page, picked)
        # another window (or `freehand login …` in a terminal) makes B the default for new conversations
        assert connections.post(client, operation="activate", id=b)[0] == 200
        time.sleep(1.0)
        e2e._type(page, "hello")
        e2e._press(page, "Enter", 13)
        # no session starts on B behind the person's back: the text is back in the composer and the notice names
        # the new default and the model the message would use there
        held_en = (f"The default connection changed to “B” elsewhere: this message would start the session there "
                   f"with b-default, not {picked}. Press Enter again to send it there, or pick another model.")
        page.wait_for(f"{INPUT} === 'hello' && {NOTICE} === {json.dumps(held_en)}")
        held = {"requests": sent_models(srv_a, srv_b), "notice": page.eval(NOTICE),
                "session": page.eval("view.session"),
                "chip": page.eval("document.getElementById('model').title").split("\n")[0]}
        assert held["notice"] == held_en, held
        assert held["requests"] == {"A": [], "B": []}, held
        assert held["session"] is None, held
        assert held["chip"] == "b-default", held          # the chip no longer promises the pick
        time.sleep(1.0)                                  # and nothing arrives late either
        assert sent_models(srv_a, srv_b) == {"A": [], "B": []}
        # the person sends again: now the session starts on the new default, with its model, and the text goes there
        e2e._press(page, "Enter", 13)
        page.wait_for("Boolean(view.session) && Boolean(view.state)")
        deadline = time.time() + 15
        while time.time() < deadline and not srv_b.requests:
            time.sleep(0.2)
        page.wait_for("!view.state.busy")
        cfg = client.hub.controller(page.eval("view.session")).agent.cfg
        assert sent_models(srv_a, srv_b) == {"A": [], "B": ["b-default"]}
        assert cfg["connection_id"] == b and cfg["model"] == "b-default"
    finally:
        srv_a.close()
        srv_b.close()


def test_held_notice_is_translated_to_chinese(client, chrome_page, monkeypatch):
    page = chrome_page
    (a, srv_a), (b, srv_b) = services(client, monkeypatch)
    try:
        start(page, client, wb.create(client))
        page.eval("newConversation()")
        page.wait_for("!view.session && Boolean(view.overview)")
        page.eval("freehandLanguage('zh')")
        pick(page, "shared")
        assert connections.post(client, operation="activate", id=b)[0] == 200
        e2e._type(page, "hello")
        e2e._press(page, "Enter", 13)
        held_zh = ("默认连接已在别处更改为“B”：这条消息会在那里以 b-default 开始会话，而不是 shared。"
                   "再按一次 Enter 就会在那里发送，或重新选择模型。")
        page.wait_for(f"{INPUT} === 'hello' && {NOTICE} === {json.dumps(held_zh)}")
        assert page.eval(NOTICE) == held_zh
        assert sent_models(srv_a, srv_b) == {"A": [], "B": []}
    finally:
        srv_a.close()
        srv_b.close()


def test_pick_with_no_outside_change_sends_as_picked(client, chrome_page, monkeypatch):
    page = chrome_page
    (a, srv_a), (b, srv_b) = services(client, monkeypatch)
    try:
        start(page, client, wb.create(client))
        page.eval("newConversation()")
        page.wait_for("!view.session && Boolean(view.overview)")
        pick(page, "shared")
        e2e._type(page, "hello")
        e2e._press(page, "Enter", 13)
        page.wait_for("Boolean(view.session) && Boolean(view.state)")
        deadline = time.time() + 15
        while time.time() < deadline and not srv_a.requests:
            time.sleep(0.2)
        page.wait_for("!view.state.busy")
        cfg = client.hub.controller(page.eval("view.session")).agent.cfg
        assert sent_models(srv_a, srv_b) == {"A": ["shared"], "B": []}
        assert cfg["connection_id"] == a and cfg["model"] == "shared"
    finally:
        srv_a.close()
        srv_b.close()
