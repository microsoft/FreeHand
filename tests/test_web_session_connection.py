"""Web and desktop session connection picker, header provenance, and mid-turn queueing."""
from __future__ import annotations

import json

from fakes import FakeResponses, call, say
from fake_providers import FakeChat
from freehand import session
from repl_driver import wait_until
import test_connections as conn
import test_web_e2e as e2e
from test_web_workbench import start
import test_workbench as wb

chrome_page = e2e.chrome_page
client = wb.client


def test_web_session_connection_picker_and_header_provenance(client, chrome_page, tmp_path):
    resp_srv = FakeResponses([
        [call("bash", 1, command="sleep 1.2; echo slow")],
        [say("Done on A.")],
    ])
    chat_srv = FakeChat([{"content": "Now on B."}])
    try:
        a = conn.add(client, "Alpha OpenAI", {
            "provider": "openai-responses",
            "api_base": resp_srv.url + "/v1",
            "auth": "none",
            "model": "gpt-6.1-sol",
        }, default=True)
        b = conn.add(client, "Beta DeepSeek", {
            "provider": "openai-chat",
            "api_base": chat_srv.url + "/v1",
            "auth": "none",
            "model": "deepseek-v4-pro",
        })
        session.set_trust(tmp_path, True)
        sid = wb.create(client)
        page = chrome_page
        start(page, client, sid)

        # Header shows the current connection name.
        page.wait_for("!document.getElementById('head-connection').hidden")
        assert page.eval("document.getElementById('head-connection').textContent") == "Alpha OpenAI"

        # Clicking the header connection opens the connection picker with service & default model.
        page.eval("document.getElementById('head-connection').click()")
        page.wait_for("document.querySelectorAll('.pop.connections button').length >= 2")
        rows = page.eval("[...document.querySelectorAll('.pop.connections button')].map((b) => ({"
                         "id: b.dataset.connection, "
                         "name: b.querySelector('.name')?.textContent, "
                         "source: b.querySelector('.source')?.textContent, "
                         "current: b.classList.contains('current')}))")
        alpha = next(r for r in rows if r["id"] == a)
        beta = next(r for r in rows if r["id"] == b)
        assert alpha["current"] is True and "gpt-6.1-sol" in alpha["source"]
        assert beta["current"] is False and "deepseek-v4-pro" in beta["source"]

        # Switch to Beta DeepSeek from the picker.
        page.eval(f"document.querySelector('.pop.connections button[data-connection={json.dumps(b)}]').click()")
        page.wait_for("document.getElementById('head-connection').textContent === 'Beta DeepSeek'")
        page.wait_for("view.state.connection === " + json.dumps(b))
        assert page.eval("modelNow()") == "deepseek-v4-pro"
        assert session.read_settings()["active_connection"] == a

        # Switch back via the model picker's connection bar.
        page.eval("pickModelAndEffort()")
        page.wait_for("Boolean(document.querySelector('.pop.models .model-connection button'))")
        assert "Beta DeepSeek" in page.eval("document.querySelector('.pop.models .model-connection').textContent")
        page.eval("document.querySelector('.pop.models .model-connection button').click()")
        page.wait_for("document.querySelectorAll('.pop.connections button').length >= 2")
        page.eval(f"document.querySelector('.pop.connections button[data-connection={json.dumps(a)}]').click()")
        page.wait_for("document.getElementById('head-connection').textContent === 'Alpha OpenAI'")

        # Run a turn and queue a connection switch mid-turn via /connection command.
        page.eval("setInput('slow task'); send()")
        wait_until(lambda: page.eval("Boolean(view.state?.busy)"), what="turn busy")
        page.eval("runCommand('/connection')")
        page.wait_for("document.querySelectorAll('.pop.connections button').length >= 2")
        page.eval(f"document.querySelector('.pop.connections button[data-connection={json.dumps(b)}]').click()")
        page.wait_for("Boolean(view.state?.pending?.connection)")
        assert page.eval("view.state.connection") == a
        page.wait_for("!view.state.busy && view.state.connection === " + json.dumps(b), timeout=15)
        assert page.eval("document.getElementById('head-connection').textContent") == "Beta DeepSeek"
        assert not page.exceptions
        assert not page.console_errors
    finally:
        resp_srv.close()
        chat_srv.close()
