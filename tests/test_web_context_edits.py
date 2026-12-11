"""The browser's look at what a context edit did: the API behind it, and the drawer a line of the conversation opens."""
from __future__ import annotations

import threading

import test_web_e2e as e2e
from fakes import FakeResponses, say
from freehand import control, server, session
from freehand.runtime.agent import Agent
from test_contextlog import SAID, edited_session
from test_server import Client

chrome_page = e2e.chrome_page


def test_the_api_lists_the_edits_and_says_what_one_did(tmp_path):
    d = edited_session(tmp_path, edits=2)
    c = Client(tmp_path)
    try:
        at = f"/api/sessions/{d.name}/context/edits"
        status, found = c.request(at)
        assert status == 200 and [(e["n"], e["who"], e["changed"]) for e in found["edits"]] == [
            (1, "model", 1), (2, "model", 1)]
        assert all("tokens" in e["note"] for e in found["edits"])                # as the conversation says it
        said = [ev for ev in control.history(d) if ev["type"] == "context_edit"]
        assert [abs(ev["at"] - e["ts"]) < 1 for ev, e in zip(said, found["edits"])] == [True, True]
        status, one = c.request(at + "/1")
        assert status == 200 and one["said"] == SAID and one["note"] == found["edits"][0]["note"]
        (item,) = [i for i in one["items"] if i["op"] != "kept"]
        assert item["folded"] and ["+", "[listing trimmed]"] in item["lines"] and ["-", "line 150"] not in item["lines"]
        status, whole = c.request(at + "/1?full=1")
        assert ["-", "line 150"] in [i for i in whole["items"] if i["op"] != "kept"][0]["lines"]
        assert c.request(at + "/3")[0] == 409 and c.request(at + "/last")[0] == 404
        assert c.request(at, token=False)[0] in (401, 403)                       # what the model cut is not public
    finally:
        c.close()


def test_a_session_nobody_edited_has_no_edits(tmp_path):
    srv = FakeResponses([[say("Hi.")]])
    try:
        session.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        a = Agent(d)
        a.start()
        a.submit("hello")
    finally:
        srv.close()
    c = Client(tmp_path)
    try:
        assert c.request(f"/api/sessions/{d.name}/context/edits") == (200, {"edits": []})
    finally:
        c.close()


def test_the_line_about_an_edit_opens_the_drawer_on_what_it_changed(tmp_path, isolated_home, chrome_page):
    d = edited_session(tmp_path, edits=2)
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page = chrome_page
    drawer = "document.getElementById('drawer-body').textContent"
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        page.eval(f"void openSession({d.name!r})")
        page.wait_for("document.querySelectorAll('#log .ctx button.what').length === 2")
        page.eval("document.querySelectorAll('#log .ctx button.what')[0].click()")           # the first edit's line
        page.wait_for(f"view.drawer === 'context' && {drawer}.includes('Edit 1 of 2')")
        text = page.eval(drawer)
        assert "What the model said before it edited" in text and SAID in text
        assert "[listing trimmed]" in text and "more removed lines" in text and "−line 150" not in text
        assert page.eval("document.querySelector('#drawer-tools [aria-pressed=true]').textContent") == "Edits"
        assert page.eval("[...document.querySelectorAll('.edit-list button')].map((b) => "
                         "b.querySelector('.st').textContent + b.getAttribute('aria-current'))") == [
            "Edit 2false", "Edit 1true"]                                                      # newest first
        page.eval("freehandLanguage('zh')")                                                   # the labels, not the diff
        page.wait_for("document.querySelector('#drawer-tools [aria-pressed=true]').textContent === '编辑记录'")
        assert "模型在编辑前说的话" in page.eval(drawer) and SAID in page.eval(drawer)
        page.eval("freehandLanguage('en')")
        page.wait_for("document.querySelector('#drawer-tools [aria-pressed=true]').textContent === 'Edits'")
        bars = page.eval("[...document.querySelectorAll('.edit-bars .strip')].map((s) => "
                         "[s.getBoundingClientRect().width, s.querySelector('i.mark').getBoundingClientRect().width])")
        assert bars[0][0] > bars[1][0] > 0 and min(bars[0][1], bars[1][1]) >= 4               # smaller, and seen
        page.eval("[...document.querySelectorAll('#drawer-body > button')].find((b) => "
                  "b.textContent === 'Show every line').click()")
        page.wait_for(f"{drawer}.includes('−line 150')")
        page.eval("document.querySelector('.edit-list button').click()")                       # the newest edit
        page.wait_for(f"{drawer}.includes('Edit 2 of 2') && {drawer}.includes('[rows trimmed]')")
        page.eval("[...document.querySelectorAll('#drawer-tools button')].find((b) => b.textContent === 'Now').click()")
        page.wait_for("Boolean(document.querySelector('#drawer-body table.items'))")
        assert "Edit 2 of 2" not in page.eval(drawer)
        page.eval("void showContext()")                                       # the menu: what it holds now
        page.wait_for("document.querySelector('#drawer-tools [aria-pressed=true]').textContent === 'Now'")
        assert not page.exceptions
    finally:
        httpd.shutdown()
        httpd.server_close()
