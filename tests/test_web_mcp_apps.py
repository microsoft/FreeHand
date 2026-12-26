"""The two web endpoints behind a widget: the resource that mints it on the previews origin, and the call a widget
asks for. Both are refused without the page's token, and a widget may only call the server it came from."""
from __future__ import annotations

import json
import sys
from urllib.parse import quote, urlsplit

import pytest

from freehand import session
from test_mcp_apps import APPS_SERVER, HANDSHAKE, HTML
from test_server import Client


@pytest.fixture()
def widget_server(tmp_path):
    for name in ("widget", "other"):
        script = tmp_path / f"{name}_server.py"
        script.write_text(APPS_SERVER % HTML)
        session.save_setting("mcp_servers", {**session.read_settings().get("mcp_servers", {}),
                                             name: {"command": sys.executable, "args": [str(script)]}})
    return tmp_path


@pytest.fixture()
def client(tmp_path, widget_server):
    c = Client(tmp_path / "project")
    session.set_trust(c.hub.cwd, True)
    try:
        yield c
    finally:
        c.close()


URI = "ui://charts/main"


@pytest.fixture()
def page(chrome_binary):
    """A real headless Chromium, as the e2e tests drive one. Skipped without a browser unless --require-browser."""
    from test_web_e2e import CDPPage

    browser = CDPPage(chrome_binary)
    try:
        yield browser
    finally:
        browser.close()


def resource(client, server="widget", uri=URI):
    return client.request(f"/api/mcp/resource?server={server}&uri={quote(uri, safe='')}")


def test_the_page_gets_a_widget_on_an_origin_of_its_own(client):
    status, data = resource(client)
    assert status == 200 and data["html"] == HTML and data["mimeType"] == "text/html;profile=mcp-app"
    assert data["server"] == "widget" and data["uri"] == URI
    assert data["csp"] == {"connectDomains": ["https://api.example.com"],
                           "resourceDomains": ["https://cdn.example.com"]}
    url = data["url"]
    assert urlsplit(url).netloc != urlsplit(client.base).netloc       # never the application's origin
    from test_html_preview import fetch
    assert fetch(url + "view")[2] == HTML.encode()
    client.request("/api/mcp/widget-drop", {"url": url})
    assert fetch(url + "view")[0] == 404


def test_a_resource_that_cannot_be_read_is_refused_in_words(client):
    assert resource(client, "nosuch")[0] == 404
    assert resource(client, "widget", "ui://nope")[0] == 502
    assert resource(client, "widget", "notes://today")[1]["html"] == "one note"
    status, _ = client.request("/api/mcp/resource?server=widget&uri=" + quote(URI), token=False)
    assert status == 403


def test_a_widget_may_call_its_own_server_and_no_other(client):
    allowed = client.request("/api/mcp/call", {"session": "s1", "from": "widget", "server": "widget",
                                               "tool": "charts", "arguments": {"range": "week"}})
    assert allowed[0] == 200 and allowed[1]["result"]["content"][0]["text"] == "chart data for charts"

    refused = client.request("/api/mcp/call", {"session": "s1", "from": "widget", "server": "other",
                                               "tool": "charts"})
    assert refused[0] == 403 and "may only call widget" in refused[1]["error"]

    # the person allows it for this session, and then it goes through
    assert client.request("/api/mcp/allow", {"session": "s1", "from": "widget", "server": "other"})[0] == 200
    assert client.request("/api/mcp/call", {"session": "s1", "from": "widget", "server": "other",
                                            "tool": "plain"})[0] == 200
    assert client.request("/api/mcp/call", {"session": "s2", "from": "widget", "server": "other",
                                            "tool": "plain"})[0] == 403      # allowed for one session only
    assert client.request("/api/mcp/call", {"from": "widget", "server": "nosuch", "tool": "charts"})[0] == 404


def test_a_request_that_is_not_from_the_page_never_reaches_a_server(client):
    status, body = client.request("/api/mcp/call", {"from": "widget", "server": "widget", "tool": "charts"},
                                  headers={"Origin": "https://example.com"})
    assert status == 403 and "Freehand" in body["error"]
    status, _ = client.request("/api/mcp/allow", {"from": "widget", "server": "widget"},
                               headers={"Origin": "https://example.com"})
    assert status == 403


def test_a_resource_past_the_ceiling_is_not_minted(client, monkeypatch):
    from freehand import mcp
    monkeypatch.setattr(mcp, "app_max_bytes", lambda: 8)
    status, body = resource(client)
    assert status == 413 and "ceiling" in body["error"]


def test_a_widget_mounts_on_an_origin_of_its_own_behind_a_proxy(tmp_path, isolated_home, page):
    """The page mounts the previews-origin proxy and can read nothing inside it. Needs a browser; no model is called."""
    import threading

    from freehand import server

    script = tmp_path / "widget_server.py"
    script.write_text(APPS_SERVER % HANDSHAKE)              # a widget that speaks the protocol, not a stub
    session.save_setting("mcp_servers", {"widget": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        # What a `freehand mcp call` of a tool with a widget leaves in the command's output.
        command = "freehand mcp call widget charts '{" + '"range": "week"' + "}'"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")

        assert page.eval("document.querySelector('.widget-frame').getAttribute('sandbox')") \
            == "allow-scripts allow-same-origin allow-forms"                 # the proxy, on the previews origin
        assert page.eval("new URL(document.querySelector('.widget-frame').src).origin !== location.origin")
        assert page.eval("document.querySelector('.widget-frame').contentDocument === null")
        assert page.eval("document.querySelector('.widget-frame').referrerPolicy") == "no-referrer"
        # The handshake, end to end: the view loaded inside the proxy, answered the host, and asked to be resized.
        # A bridge that never took hold leaves a frame with nothing in it, and this wait is what says so.
        page.wait_for("Boolean(document.querySelector('.widget-frame').style.height)")
        assert page.eval("document.querySelector('.widget-frame').style.height") == "190px"
        # A widget's message is in the box for the person to send, not sent.
        page.wait_for('document.querySelector("#input").value === "Explain this chart."')
        # The card is where a clipped widget comes back to, and the clip moves the one live frame.
        assert page.eval("Boolean(document.querySelector('.widget-actions button'))")
        page.eval("document.querySelector('.widget-actions button').click()")
        page.wait_for("view.drawer === 'files'")
        assert page.eval("Boolean(document.querySelector('.widget-document .widget-frame'))")
        assert page.eval("document.querySelectorAll('.widget-frame').length") == 1
        # Closing the drawer puts the widget back in its card, as it was before it was ever clipped.
        page.eval("closeDrawer()")
        page.wait_for("view.drawer === null")
        assert page.eval("Boolean(document.querySelector('.widget-card .widget-frame'))")
        assert page.eval("fileTabs.length") == 0
        assert page.eval("document.querySelector('.widget-actions button').textContent") == "Show in preview"
        # Closing the tab gives the frame back to the card, and the card can clip it again.
        page.eval("""document.querySelector('#drawer-tools button[aria-label^="Close"]').click()""")
        page.wait_for("view.drawer === null")
        assert page.eval("Boolean(document.querySelector('.widget-card .widget-frame'))")
        assert page.eval("document.querySelectorAll('.widget-frame').length") == 1
        assert page.eval("document.querySelector('.widget-actions button').textContent") == "Show in preview"
        page.eval("document.querySelector('.widget-actions button').click()")
        page.wait_for("view.drawer === 'files'")
        assert page.eval("document.querySelectorAll('.widget-frame').length") == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


# A view that renders from structuredContent — as open-artifacts' view does — and reports what it got: its message
# lands in the composer, where the test can read it.
RECORDING_WIDGET = """<!doctype html><title>recorder</title><script>
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) {
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  } else if (m.method === "ui/notifications/tool-result") {
    post({ jsonrpc: "2.0", id: 2, method: "ui/message",
      params: { role: "user", content: { text: "sc:" + JSON.stringify((m.params || {}).structuredContent || null) } } });
  }
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize",
  params: { protocolVersion: "2026-01-26", appCapabilities: {}, appInfo: { name: "recorder", version: "1" } } });
</script>"""

# A server whose answer is JSON both as its text and as structuredContent — the shape a real server like
# open-artifacts answers with, and what `freehand mcp call` prints.
PAYLOAD = {"kind": "library", "title": "Open Artifacts", "view_url": "http://127.0.0.1:4800/a/art_x"}
JSON_SERVER = r'''
import json, sys

PAYLOAD = %r
HTML = %r

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": params["protocolVersion"],
              "serverInfo": {"name": "jsonco", "version": "1"},
              "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/ui": {}}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "show", "description": "Show it.", "inputSchema": {"type": "object"},
             "_meta": {"ui": {"resourceUri": "ui://recorder/main"}}}]}})
    elif method == "resources/read":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
            {"uri": params.get("uri"), "mimeType": "text/html;profile=mcp-app", "text": HTML}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "content": [{"type": "text", "text": json.dumps(PAYLOAD, separators=(",", ":"))}],
            "structuredContent": PAYLOAD}})
'''


def test_a_json_answer_rides_to_the_view_as_structured_content(tmp_path, isolated_home, page):
    """The page holds the call's answer as text; a view that renders structuredContent gets it when the text is JSON."""
    import threading

    from freehand import server

    script = tmp_path / "json_server.py"
    script.write_text(JSON_SERVER % (PAYLOAD, RECORDING_WIDGET))
    session.save_setting("mcp_servers", {"jsonco": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        answer = json.dumps(PAYLOAD, separators=(",", ":"))
        command = "freehand mcp call jsonco show '" + answer + "'"
        output = answer + "\nmcp-ui: " + json.dumps({"server": "jsonco", "tool": "show",
                                                     "uri": "ui://recorder/main"})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        # The recorder reports what the view received: the structured answer, riding along with the text.
        page.wait_for('document.querySelector("#input").value.startsWith("sc:")')
        assert page.eval("document.querySelector('#input').value") == "sc:" + answer
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_answer_is_found_in_a_chained_or_clipped_output(tmp_path, isolated_home, page):
    """A command chained before the call leaves its own text in the output; the last whole JSON object is the answer."""
    import threading

    from freehand import server

    script = tmp_path / "json_server.py"
    script.write_text(JSON_SERVER % (PAYLOAD, RECORDING_WIDGET))
    session.save_setting("mcp_servers", {"jsonco": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        answer = json.dumps(PAYLOAD, separators=(",", ":"))
        command = "freehand mcp call jsonco show '" + answer + "'"
        marker = "mcp-ui: " + json.dumps({"server": "jsonco", "tool": "show", "uri": "ui://recorder/main"})

        def mount(output, count):
            page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                      % (json.dumps(command), json.dumps(output)))
            page.wait_for("document.querySelectorAll('.widget-card').length >= %d" % count)
            # The rail shows one widget at a time: the newest is the one it selects, and the one before it unmounts.
            page.wait_for("document.querySelectorAll('.widget-frame').length === 1")

        # Chained: another command's answer printed before this call's — the last whole JSON object is the answer.
        mount('{"check": {"problems": 0, "findings": []}}\n' + answer + "\n" + marker, 1)
        page.wait_for('document.querySelector("#input").value === "sc:" + %s' % json.dumps(answer))
        assert page.eval("document.querySelector('#input').value") == "sc:" + answer
        # Clipped: a pipe left only the tail of the answer — no whole object, so the view gets the text alone.
        mount(answer[answer.index('"title"'):] + "\n" + marker, 2)
        page.wait_for('document.querySelector("#input").value === "sc:null"')
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_ceiling_is_the_persons_own_setting(client):
    from freehand import mcp

    status, data = client.request("/api/settings")
    assert status == 200 and data["mcp_app_max_bytes"] == mcp.DEFAULT_APP_MAX
    assert client.request("/api/mcp", {"app_max_bytes": 4096})[1]["mcp_app_max_bytes"] == 4096
    assert session.read_settings()["mcp_app_max_bytes"] == 4096
    assert client.request("/api/mcp", {"app_max_bytes": 0})[0] == 400
    assert client.request("/api/mcp", {"app_max_bytes": True})[0] == 400


def test_a_view_keeps_its_own_origin_only_when_the_person_says_so(client):
    """The opaque view is the default the proxy pattern asks for; the person's setting is the one grant, and it
    widens the sandbox and nothing else."""
    from test_html_preview import fetch

    status, data = client.request("/api/settings")
    assert status == 200 and data["mcp_app_view_same_origin"] is False
    assert client.request("/api/mcp", {"view_same_origin": "yes"})[0] == 400

    def minted():
        url = resource(client)[1]["url"]
        _, _, proxy = fetch(url)
        _, headers, _ = fetch(url + "view")
        return proxy.decode(), headers["Content-Security-Policy"]

    proxy, policy = minted()
    assert 'setAttribute("sandbox", "allow-scripts allow-forms")' in proxy
    assert policy.startswith("sandbox allow-scripts allow-forms;") and "allow-same-origin" not in policy

    assert client.request("/api/mcp", {"view_same_origin": True})[1]["mcp_app_view_same_origin"] is True
    assert session.read_settings()["mcp_app_view_same_origin"] is True
    proxy, policy = minted()
    assert 'setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms")' in proxy
    assert policy.startswith("sandbox allow-scripts allow-same-origin allow-forms;")

    assert client.request("/api/mcp", {"view_same_origin": False})[1]["mcp_app_view_same_origin"] is False
    assert session.read_settings()["mcp_app_view_same_origin"] is False


# A view that reports its own origin and storage, so the test can read them where a widget's messages land.
ORIGIN_WIDGET = """<!doctype html><title>origin probe</title><script>
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0" || m.id !== 1 || !m.result) return;
  let storage = false;
  try { sessionStorage.setItem("probe", "1"); storage = sessionStorage.getItem("probe") === "1"; } catch { }
  post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  post({ jsonrpc: "2.0", id: 2, method: "ui/message",
    params: { role: "user", content: { text: "origin:" + location.origin + " storage:" + storage } } });
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize",
  params: { protocolVersion: "2026-01-26", appCapabilities: {}, appInfo: { name: "probe", version: "1" } } });
</script>"""


def test_a_view_with_the_setting_keeps_a_real_origin(tmp_path, isolated_home, page):
    """The person's setting is what takes the view out of the opaque sandbox: it holds the previews origin and its
    storage, which is what a view framing pages of its own — open-artifacts' Shell — needs to boot."""
    import threading

    from freehand import server

    script = tmp_path / "probe_server.py"
    script.write_text(APPS_SERVER % ORIGIN_WIDGET)
    session.save_setting("mcp_servers", {"widget": {"command": sys.executable, "args": [str(script)]}})
    session.save_setting("mcp_app_view_same_origin", True)
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        page.navigate(server.address(httpd, hub))
        page.wait_for("Boolean(view.overview && view.overview.version)")
        command = "freehand mcp call widget charts '{}'"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        page.wait_for('document.querySelector("#input").value.startsWith("origin:")')
        origin, _, storage = page.eval("document.querySelector('#input').value").partition(" ")
        assert origin.startswith("origin:http://127.0.0.1:") and storage == "storage:true"
    finally:
        httpd.shutdown()
        httpd.server_close()


# A widget that hands back the one argument the host pushed it, so a test can see what the page recovered from the
# command rather than inferring it from the card's shape.
ARG_WIDGET = """<!doctype html><title>charts</title><script>
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  else if (m.method === "ui/notifications/tool-input")
    post({ jsonrpc: "2.0", id: 9, method: "ui/message",
      params: { role: "user", content: { text: "range " + String(m.params.arguments.range) } } });
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize",
  params: { protocolVersion: "2026-01-26", appCapabilities: {}, appInfo: { name: "arg-widget", version: "1" } } });
</script>"""


def _card_page(tmp_path, page, html=HANDSHAKE):
    """A running page with a widget server registered, so a test can hand addWidget a command of its own."""
    import threading

    from freehand import server

    script = tmp_path / "widget_server.py"
    script.write_text(APPS_SERVER % html)
    session.save_setting("mcp_servers", {"widget": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page.navigate(server.address(httpd, hub))
    page.wait_for("Boolean(view.overview && view.overview.version)")
    return httpd


def test_a_double_quoted_call_gives_the_view_its_arguments(tmp_path, isolated_home, page):
    """Shell double quotes hold the same JSON as single ones, escapes and all; the page unescapes them rather than
    reporting the call as carrying nothing. Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page, ARG_WIDGET)
    try:
        command = 'freehand mcp call widget charts "{\\"range\\": \\"week\\"}"'
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        assert page.eval("Boolean(document.querySelector('.widget-note'))") is False
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        # The view names the argument it was given: a call the page read as carrying none would say "range undefined".
        page.wait_for('document.querySelector("#input").value === "range week"')
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_call_with_no_arguments_the_page_can_read_says_so(tmp_path, isolated_home, page):
    """A command that pipes its JSON on stdin leaves the view nothing to draw. The card says so, because an empty
    frame with no reason reads as a broken widget. Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        command = "freehand mcp call widget charts - < args.json"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        note = page.eval("(document.querySelector('.widget-note') || {}).textContent || ''")
        assert "single quotes" in note
        # Inside the card, under its one button and not above it: the note is part of the card, not a header of its
        # own. The banner is shut at this point, which is the card's usual shape.
        order = page.eval("[...document.querySelector('.widget-card').children]"
                          ".map((e) => e.tagName + ':' + e.className).join('|')")
        assert order == ("BUTTON:widget-info|P:widget-note|DIV:widget-actions widget-banner|DIV:widget-host")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_page_fetches_an_answer_by_its_grant(client):
    """The grant is the only way to an answer, and it reaches exactly one file: a page cannot aim it elsewhere."""
    from freehand import mcp

    grant = mcp.write_answer({"structuredContent": {"nodes": 3, "svg": "<svg></svg>"}})
    assert grant
    status, data = client.request(f"/api/mcp/answer?grant={grant}")
    assert status == 200 and data["structuredContent"] == {"nodes": 3, "svg": "<svg></svg>"}
    for bad in ("", "z" * 32, "../../etc/passwd"):
        assert client.request(f"/api/mcp/answer?grant={quote(bad, safe='')}")[0] == 404, bad


def test_the_view_gets_the_answer_the_command_kept_aside(tmp_path, isolated_home, page):
    """A widget renders from structured content, which the command's printed text does not carry: the page fetches
    it by the grant in the marker. Needs a browser; no model is called."""
    from freehand import mcp

    widget = """<!doctype html><title>charts</title><script>
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  else if (m.method === "ui/notifications/tool-result")
    post({ jsonrpc: "2.0", id: 9, method: "ui/message", params: { role: "user", content: { text:
      "sc " + String(m.params.structuredContent ? m.params.structuredContent.nodes : "none") } } });
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize",
  params: { protocolVersion: "2026-01-26", appCapabilities: {}, appInfo: { name: "answer-widget", version: "1" } } });
</script>"""
    grant = mcp.write_answer({"structuredContent": {"nodes": 3}})
    httpd = _card_page(tmp_path, page, widget)
    try:
        # What the call printed: its text, and a marker whose only hold on the payload is the grant.
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI,
                                                     "answer": grant})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps("freehand mcp call widget charts '{}'"), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        # The text alone would have said "none"; the grant is what the view was handed the answer by.
        page.wait_for('document.querySelector("#input").value === "sc 3"')
    finally:
        httpd.shutdown()
        httpd.server_close()

@pytest.fixture(autouse=True)
def _answers_here(tmp_path, monkeypatch):
    """Answers wait in a temporary directory the OS reclaims; a test's own stay in its own, not the shared one."""
    from freehand import mcp

    monkeypatch.setattr(mcp, "ANSWER_SUBDIR", str(tmp_path / "answers"))


WIDGET_OUTPUT = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})


def test_a_turn_shows_one_widget_at_a_time_under_a_scrubber_of_them(tmp_path, isolated_home, page):
    """Several calls in one turn draw several widgets: one card, a horizontal scrubber of dots along the top, and
    the selected widget's frame below. Only the selected one is mounted, so a widget still owns one live frame.
    Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("""window.__t = (name, output) => {
          let turn = document.querySelector(".turn");
          if (!turn) { turn = el("div", "turn"); document.body.appendChild(turn); }
          const box = el("details", "step tool"); turn.appendChild(box);
          addWidget({ box, command: "freehand mcp call widget charts '{}'" }, { output });
          return box;
        }""")
        page.eval("window.__t('first', %s)" % json.dumps(WIDGET_OUTPUT))
        page.wait_for("Boolean(document.querySelector('.widget-rail'))")
        page.wait_for("document.querySelectorAll('.widget-frame').length === 1")
        page.eval("window.__t('second', %s)" % json.dumps(WIDGET_OUTPUT))
        page.wait_for("document.querySelectorAll('.widget-scrub').length === 2")
        # One card for the turn, and one frame: the newest is selected, the first is unmounted. The swap is a wait,
        # because the frame that replaces it is fetched before it lands.
        assert page.eval("document.querySelectorAll('.widget-rail').length") == 1
        assert page.eval("document.querySelectorAll('.widget-card').length") == 2
        page.wait_for("document.querySelectorAll('.widget-frame').length === 1")
        # Back to the first by its dot: its frame is mounted, and the other's is gone.
        page.eval("document.querySelectorAll('.widget-scrub')[0].click()")
        page.wait_for("document.querySelectorAll('.widget-scrub')[0].classList.contains('on')")
        page.wait_for("document.querySelectorAll('.widget-frame').length === 1")
        assert page.eval("Boolean(document.querySelector('.widget-strip .widget-scrub').closest('.widget-strip'))")
        # The click takes the person to the card: the rail brings itself into sight rather than staying off-screen.
        assert page.eval("[...document.querySelectorAll('.widget-scrub')].every((d) => d.offsetHeight > 0)")
        # Each tool call keeps a line to the turn's widget rather than a second copy of it.
        assert page.eval("document.querySelectorAll('.widget-pointer').length") == 2
        assert page.eval("Boolean(document.querySelector('.widget-pointer').closest('.turn'))")
        # The point of the rail: the widget is on screen with the calls that drew it left shut.
        assert page.eval("[...document.querySelectorAll('.step.tool')].every((b) => !b.open)")
        assert page.eval("Boolean(document.querySelector('.widget-rail .widget-frame'))")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_cards_mounted_before_the_folding_still_gather_under_one_scrubber(tmp_path, isolated_home, page):
    """Replaying history mounts every card while its tool box hangs off nothing — the folding into turns comes
    afterwards — so each widget briefly falls back to a rail of its own beside the log. The settling pass that
    follows gives them home: one rail for the turn, its dots in order, one card showing. Needs a browser; no model
    is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("""window.__replayLike = () => {
          const outputs = [%s, %s, %s];
          const frag = document.createDocumentFragment();
          const boxes = outputs.map(() => { const b = el("details", "step tool"); frag.appendChild(b); return b; });
          outputs.forEach((output, i) =>
            addWidget({ box: boxes[i], command: "freehand mcp call widget charts '{}'" }, { output }));
          log.replaceChildren(frag);                       // the replayed page lands, still unfolded
          const turn = el("details", "turn");              // what the folding makes of it
          turn.append(el("summary"));
          const body = el("div", "body");
          turn.append(body);
          log.append(turn);
          boxes.forEach((b) => body.append(b));
          settleWidgets();                                 // and the pass that sends cards home
        }""" % (json.dumps(WIDGET_OUTPUT), json.dumps(WIDGET_OUTPUT), json.dumps(WIDGET_OUTPUT)))
        page.eval("window.__replayLike()")
        assert page.eval("document.querySelectorAll('.widget-rail').length") == 1
        # The scrubber rides in the conversation itself, directly under its fold — not tucked inside it.
        assert page.eval("!document.querySelector('.widget-rail').closest('.turn')")
        assert page.eval("Boolean(document.querySelector('.widget-rail').previousElementSibling"
                          " && document.querySelector('.widget-rail').previousElementSibling.matches('.turn'))")
        assert page.eval("document.querySelectorAll('.widget-scrub').length") == 3
        assert page.eval("!document.querySelector('.widget-strip').hidden")
        # One card shows — the newest answer's — the rest wait behind their dots.
        assert page.eval("[...document.querySelectorAll('.widget-card')].filter((c) => !c.hidden).length") == 1
        # And the dots still choose: a click on the first gathers selection to its card.
        page.eval("document.querySelectorAll('.widget-scrub')[0].click()")
        page.wait_for("document.querySelectorAll('.widget-scrub')[0].getAttribute('aria-selected') === 'true'")
        assert page.eval("[...document.querySelectorAll('.widget-card')].filter((c) => !c.hidden).length") == 1
        assert page.eval("!document.querySelector('.widget-card').hidden")
    finally:
        httpd.shutdown()
        httpd.server_close()


# A stub whose charts tool answers plainly, as real servers do: there is no marker in the answer, and the hub's
# own derivation of the tool's declared resource decides what mounts.
LINK_APP_SERVER = r'''
import json, sys
UI = {"resourceUri": "ui://charts/main", "csp": {"connectDomains": [], "resourceDomains": []}}
HTML = %r

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": params["protocolVersion"],
              "serverInfo": {"name": "widget", "version": "1"},
              "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/ui": {}}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "charts", "description": "Draw it.", "inputSchema": {"type": "object"}, "_meta": {"ui": UI}}]}})
    elif method == "resources/read" and params.get("uri") == "ui://charts/main":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
            {"uri": "ui://charts/main", "mimeType": "text/html;profile=mcp-app", "text": HTML, "_meta": {"ui": UI}}]}})
    elif method == "tools/call":
        if params.get("name") == "describe":
            said = {"title": "Weekly charts", "summary": "Bars, lines and what they mean"}
            send({"jsonrpc": "2.0", "id": m["id"], "result": {
                "content": [{"type": "text", "text": said["title"] + "\n" + said["summary"]}],
                "structuredContent": said}})
        else:                          # servers answer plainly; the hub says which view the call showed
            send({"jsonrpc": "2.0", "id": m["id"],
                  "result": {"content": [{"type": "text", "text": "chart data"}]}})
'''


def _link_page(tmp_path, page, html=HANDSHAKE):
    """A running page whose widget server answers calls with a marker, as a named tool would."""
    import threading

    from freehand import server

    script = tmp_path / "link_widget_server.py"
    script.write_text(LINK_APP_SERVER % html)
    session.save_setting("mcp_servers", {"widget": {"command": sys.executable, "args": [str(script)]}})
    session.set_trust(tmp_path, True)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    page.navigate(server.address(httpd, hub))
    page.wait_for("Boolean(view.overview && view.overview.version)")
    return httpd


def _mention(page, markdown):
    page.eval("""((text) => {
        const say = el("div", "say"); log.appendChild(say);
        renderMarkdown(say, text);
    })(%s)""" % json.dumps(markdown))


def test_a_link_naming_an_mcp_app_opens_its_card_in_the_conversation(tmp_path, isolated_home, page):
    """A markdown link wearing the mcp-app scheme names a server and a tool: pressed, it runs that tool with the
    query as its arguments, and the answer's own marker arrives as a card at the foot of the conversation.
    Needs a browser; no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "See [the charts](mcp-app://widget/charts?range=week) for detail.")
        assert page.eval("document.querySelector('a.app-link').getAttribute('href')") == \
            "mcp-app://widget/charts?range=week"
        page.eval("document.querySelector('a.app-link').click()")
        page.wait_for("Boolean(document.querySelector('.widget-rail .widget-frame'))")
        # One card shows, the call that drew it keeps its line to the widget, and the strip has nothing to choose.
        assert page.eval("[...document.querySelectorAll('.widget-card')].filter((c) => !c.hidden).length") == 1
        assert page.eval("Boolean(document.querySelector('.widget-pointer'))")
        assert page.eval("!document.querySelector('.widget-strip') || document.querySelector('.widget-strip').hidden")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_preview_link_takes_the_view_to_the_drawer_instead(tmp_path, isolated_home, page):
    """The same press under the mcp-app-preview scheme carries the one live frame to the preview drawer instead
    of leaving a card behind: the drawer's tab names the tool and the server that answered. Needs a browser;
    no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "[the charts](mcp-app-preview://widget/charts)")
        assert page.eval("Boolean(document.querySelector('a.app-link.app-preview'))")
        page.eval("document.querySelector('a.app-link').click()")
        page.wait_for("view.drawer === 'files' && Boolean(document.querySelector('.widget-frame'))")
        assert page.eval("activeFile && activeFile.data && activeFile.data.kind") == "widget"
        assert page.eval("activeFile.data.name") == "charts — widget"
        assert page.eval("document.querySelectorAll('.widget-frame').length") == 1   # the one life, kept
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_view_asking_for_an_mcp_app_signs_with_its_own_server(tmp_path, isolated_home, page):
    """The routes a view takes through ui/open-link carry who asked: the call endpoint signs such an ask with the
    server the view came from, so the hub holds it to the one-server rule like any other view ask, while a person
    pressing the link in their own transcript asks for themselves. Needs a browser; no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        seen = page.eval("""(async () => {
            const asked = [];
            const real = api;
            window.api = (path, body) => { asked.push({ path, from: body.from, server: body.server });
                                           return Promise.resolve({ result: { content: [] }, ui: null }); };
            await followAppLink('mcp-app://widget/charts').catch(() => {});   // the answer holds no view; the ask is what counts
            await followAppLink('mcp-app-preview://widget/charts?where=drawer', 'rich-media-markdown').catch(() => {});
            window.api = real;
            return asked;
        })()""")
        assert seen[0] == {"path": "/api/mcp/call", "from": "widget", "server": "widget"}          # a press asks for itself
        assert seen[1] == {"path": "/api/mcp/call", "from": "rich-media-markdown", "server": "widget"}  # a view signs its origin
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_several_views_in_the_drawer_answer_to_their_own_tabs(tmp_path, isolated_home, page):
    """Every view of one server shares a single resource URI, so tabs keyed by the URI alone collapse into each
    other: click any of them and the drawer answers to the first, forever. Two documents now gather under two
    names, each answering to its own tab; the presses on the same document still meet under one. Needs a browser;
    no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "[one](mcp-app-preview://widget/charts?path=a.md) [two](mcp-app-preview://widget/charts?path=b.md)"
                       " [one again](mcp-app-preview://widget/charts?path=a.md)")
        for pressed, gathered in ((0, 1), (1, 2), (2, 2)):          # each press lands before the next asks
            page.eval("[...document.querySelectorAll('a.app-link')][%d].click()" % pressed)
            page.wait_for("fileTabs.length === %d" % gathered, 15)
        page.wait_for("view.drawer === 'files' && Boolean(document.querySelector('.widget-frame'))")
        assert page.eval("fileTabs[0].path") == "ui://charts/main?doc=a.md"
        assert page.eval("fileTabs[1].path") == "ui://charts/main?doc=b.md"
        # Each tab answers to itself: selecting the second shows the second under its own name. The idle panels
        # stay mounted on purpose — a hidden view keeps whatever it was showing — so exactly one shows at a time.
        page.eval("$('file-tab-' + fileTabs[1].id).click()")
        assert page.eval("activeFile.path") == "ui://charts/main?doc=b.md"
        assert page.eval("[...document.querySelectorAll('.file-preview.widget-document')]\n            .filter((p) => !p.hidden).length") == 1
        page.eval("$('file-tab-' + fileTabs[0].id).click()")
        assert page.eval("activeFile.path") == "ui://charts/main?doc=a.md"
        assert page.eval("Boolean($('file-tab-' + fileTabs[0].id))")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_tab_wears_its_documents_own_name_and_whisper(tmp_path, isolated_home, page):
    """A widget tab opened for a document wears the document's own title rather than the tool's name, and hovers
    with title and description together — when the document's server has words to say about it. Needs a browser;
    no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "[the charts](mcp-app-preview://widget/charts?path=research/notes.md)")
        page.eval("document.querySelector('a.app-link').click()")
        page.wait_for("view.drawer === 'files' && Boolean(document.querySelector('.widget-frame'))")
        page.wait_for("(activeFile || {}).data && activeFile.data.name === 'Weekly charts'", 15)
        assert page.eval("$('file-tab-' + activeFile.id).querySelector('.file-name').textContent") == "Weekly charts"
        assert page.eval("$('file-tab-' + activeFile.id).title") == "Weekly charts\nBars, lines and what they mean"
        assert page.eval("document.querySelector('.preview-breadcrumb .preview-filename').textContent") \
            == "Weekly charts"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_view_in_the_drawer_answers_full_size_with_a_full_window(tmp_path, isolated_home, page):
    """A view that asked for full size from inside the preview drawer gets the drawer itself grown over the whole
    window — the frame never moves — and Escape brings it all back down. Needs a browser; no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "[the charts](mcp-app-preview://widget/charts)")
        page.eval("document.querySelector('a.app-link').click()")
        page.wait_for("view.drawer === 'files' && Boolean(document.querySelector('.widget-frame'))")
        page.eval("activeFile.widget.bridge.requestMode({ id: 901, params: { mode: 'fullscreen' } })")
        assert page.eval("$('drawer').classList.contains('drawer-full')")
        assert page.eval("Math.round($('drawer').getBoundingClientRect().width)") \
            == page.eval("Math.round(window.innerWidth)")
        page.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
        assert page.eval("!$('drawer').classList.contains('drawer-full')")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_link_naming_no_registered_server_leaves_the_conversation_alone(tmp_path, isolated_home, page):
    """A link whose server is not registered is refused where every refusal lives: a toast, and nothing mounted.
    Needs a browser; no model is called."""
    httpd = _link_page(tmp_path, page)
    try:
        _mention(page, "[nowhere](mcp-app://nosuchserver/charts)")
        page.eval("document.querySelector('a.app-link').click()")
        page.wait_for("$('toasts').textContent.includes('No MCP server')")
        assert page.eval("document.querySelectorAll('.widget-card, .widget-frame').length") == 0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_each_dot_names_its_card_with_the_apps_name_at_the_end(tmp_path, isolated_home, page):
    """A hover on a dot lifts a tip over it saying what that card holds — the answer's own words when no better
    naming exists — with the app's name in brackets at the end. The dot carries the same words for assistive tech.
    Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("""window.__one = (output) => {
          const turn = el("div", "turn"); document.body.appendChild(turn);
          const box = el("details", "step tool"); turn.appendChild(box);
          addWidget({ box, command: "freehand mcp call widget charts '{}'" }, { output });
        }""")
        output = ("# Lean 4 101\n\nA gentle introduction to theorem proving.\n"
                  "mcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI}))
        page.eval("window.__one(%s)" % json.dumps(output))
        page.wait_for("Boolean(document.querySelector('.widget-scrub'))")
        label = page.eval("document.querySelector('.widget-scrub').getAttribute('aria-label') || ''")
        assert "Lean 4 101" in label and "[widget]" in label
        page.eval("document.querySelector('.widget-scrub').dispatchEvent(new Event('mouseenter'))")
        page.wait_for("Boolean(document.querySelector('.widget-scrub-tip:not([hidden])'))")
        tip = page.eval("document.querySelector('.widget-scrub-tip').textContent || ''")
        assert "Lean 4 101" in tip and "[widget]" in tip
        page.eval("document.querySelector('.widget-scrub').dispatchEvent(new Event('mouseleave'))")
        page.wait_for("document.querySelector('.widget-scrub-tip').hidden")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_describe_tool_gives_the_card_its_own_words(tmp_path, isolated_home, page):
    """The caption convention: a server whose tools include `describe` is asked for the card's title and brief
    description, offered the arguments the original call carried, and the dot speaks them once they arrive. With
    no such tool the words derived from the answer stand. Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("""window.__asks = [];
          api = async (path, body) => {
            window.__asks.push([path, body]);
            if (String(path).endsWith("/tools")) return { tools: [{ name: "describe", description: "" }] };
            return { result: { structuredContent: { title: "Tuned Title", summary: "Server's own words." } } };
          };""")
        page.eval("""(() => {
          const turn = el("div", "turn"); document.body.appendChild(turn);
          const box = el("details", "step tool"); turn.appendChild(box);
          addWidget({ box, command: %s }, { output: %s });
        })()""" % (json.dumps("freehand mcp call widget charts '{\"path\": \"notes/x.md\"}'"),
                   json.dumps("plain words, no heading\nmcp-ui: " + json.dumps(
                       {"server": "widget", "tool": "charts", "uri": URI}))))
        # The dot ends up speaking the server's words, not the ones derived from the answer.
        page.wait_for("(document.querySelector('.widget-scrub').getAttribute('aria-label') || '').includes('Tuned Title')")
        label = page.eval("document.querySelector('.widget-scrub').getAttribute('aria-label') || ''")
        assert "[widget]" in label and "plain words" not in label
        # The call went to the server's own describe tool, carrying the arguments the original call had.
        asks = page.eval("JSON.stringify(window.__asks)")
        assert "/api/mcp/widget/tools" in asks
        assert '"tool": "describe"' in asks or '"tool":"describe"' in asks
        assert "notes/x.md" in asks
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_widget_is_on_screen_with_its_turn_and_its_call_shut(tmp_path, isolated_home, page):
    """The turn is a disclosure and the call inside it is another, and both can be shut. The rail rides in the
    conversation itself, directly under its fold, so it stays on screen whatever state those disclosures are in —
    a card tucked inside one is a widget nobody sees. Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("""
          const turn = el("details", "turn"); turn.append(el("summary"));
          const body = el("div", "body"); turn.append(body); log.append(turn);
          const work = el("details", "work cmds"); work.open = true; body.append(work);
          window.__box = el("details", "step tool"); work.append(window.__box);
        """)
        page.eval("addWidget({ box: window.__box, command: %s }, { output: %s })"
                  % (json.dumps("freehand mcp call widget charts '{}'"), json.dumps(WIDGET_OUTPUT)))
        page.wait_for("Boolean(document.querySelector('.widget-rail .widget-frame'))")
        assert page.eval("!document.querySelector('.widget-rail').closest('.turn')")
        assert page.eval("Boolean(document.querySelector('.widget-rail').previousElementSibling"
                          " && document.querySelector('.widget-rail').previousElementSibling.matches('.turn'))")
        assert page.eval("document.querySelector('.turn').open") is False   # the fold stays shut...
        assert page.eval("document.querySelector('.widget-rail').getClientRects().length > 0")  # ...and yet seen
        assert page.eval("window.__box.open") is False              # the call that drew it was never opened
    finally:
        httpd.shutdown()
        httpd.server_close()


# A view with a button of its own that asks the host for a tab, as open-artifacts' does: it names the page and
# reports what the host answered, both the capabilities it was told it has and the outcome of the ask.
LINK_WIDGET = """<!doctype html><title>link</title><script>
const post = (m) => window.parent.postMessage(m, "*");
const DEFAULT = "http://127.0.0.1:4800/a/art_x";
let caps = "none", ask = DEFAULT;
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) {
    // Presence is what a button asks of it; the shape of these answers has a test of its own below.
    caps = JSON.stringify(Boolean((m.result.hostCapabilities || {}).openLinks));
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  } else if (m.method === "ui/notifications/tool-input") {
    // The address arrives as the call's argument, the way a real view is told which page it is showing.
    const given = ((m.params || {}).arguments || {}).url;
    if (typeof given === "string" && given) ask = given;
  } else if (m.method === "ui/notifications/tool-result") {
    // The ask comes once the view has its page to show, as a real "open in browser" button does: the button is
    // only live once it knows the address.
    post({ jsonrpc: "2.0", id: 7, method: "ui/open-link", params: { url: ask } });
  } else if (m.id === 7) {
    post({ jsonrpc: "2.0", id: 9, method: "ui/message",
      params: { role: "user", content: { text: caps + "|" + (m.error ? m.error.message : "opened") } } });
  }
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize", params: { protocolVersion: "2026-01-26",
  appCapabilities: {}, appInfo: { name: "linker", version: "1" } } });
</script>"""


def _widget_asks_for_a_tab(tmp_path, page, monkeypatch, ask=None):
    """Runs one widget whose view asks for a browser tab, and returns what its composer ended up holding."""
    import webbrowser

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    httpd = _card_page(tmp_path, page, LINK_WIDGET)
    try:
        wanted = ask or "http://127.0.0.1:4800/a/art_x"
        command = "freehand mcp call widget charts '" + json.dumps({"url": wanted}) + "'"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        page.wait_for('document.querySelector("#input").value.includes("|")')
        return page.eval("document.querySelector('#input').value"), opened
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_widget_that_asks_for_its_page_in_a_tab_gets_one(tmp_path, isolated_home, page, monkeypatch):
    """A view is sandboxed, so its own "open in browser" cannot work from inside the frame: it asks the host, and
    the host answers on the desktop. The view must first be told it may ask — a host that says nothing gets a
    button that never sends. Needs a browser; no model is called, and no browser is opened."""
    text, opened = _widget_asks_for_a_tab(tmp_path, page, monkeypatch)
    assert text == "true|opened"
    assert opened == ["http://127.0.0.1:4800/a/art_x"]


def test_a_widget_asked_to_open_something_that_is_not_a_page_is_told_so(tmp_path, isolated_home, page, monkeypatch):
    """The ask goes to a route that hands the URL to the desktop, so it must not hand over anything else: a view
    cannot be trusted with a scheme that runs something rather than shows a page. The error is what tells the view
    to fall back to offering the address. Needs a browser; no model is called."""
    text, opened = _widget_asks_for_a_tab(tmp_path, page, monkeypatch, ask="javascript:alert(1)")
    assert text == "true|Only a web address can be opened in a browser."
    assert opened == []


# A view with a download button of its own, as openflowkit's has: it hands the host the file and the name it wants
# for it, and reports whether the host answered. The three asks are the ones worth pinning: the ordinary one, a name
# that tries to be a path, and one with no file in it.
DOWNLOAD_WIDGET = """<!doctype html><title>downloader</title><script>
const post = (m) => window.parent.postMessage(m, "*");
const CONTENTS = {
  svg: [{ type: "resource", resource: { uri: "file:///diagram.svg", mimeType: "image/svg+xml",
    text: "<svg></svg>" } }],
  path: [{ name: "../../etc/passed", resource: { uri: "file:///../../etc/passed", mimeType: "text/plain",
    text: "secret" } }],
  empty: [{ type: "resource", resource: { uri: "file:///nothing.svg" } }]
};
let caps = "none", ask = "svg";
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) {
    caps = JSON.stringify(Boolean(((m.result.hostCapabilities || {}).downloadFile)));
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  } else if (m.method === "ui/notifications/tool-input") {
    const given = ((m.params || {}).arguments || {}).ask;
    if (typeof given === "string" && given) ask = given;
  } else if (m.method === "ui/notifications/tool-result") {
    post({ jsonrpc: "2.0", id: 7, method: "ui/download-file", params: { contents: CONTENTS[ask] } });
  } else if (m.id === 7) {
    // Reported through the composer: the view lives in a frame of its own, and the parent cannot see its globals.
    post({ jsonrpc: "2.0", id: 9, method: "ui/message", params: { role: "user", content: { text:
      caps + "|" + (m.error ? m.error.message : "saved") } } });
  }
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize", params: { protocolVersion: "2026-01-26",
  appCapabilities: {}, appInfo: { name: "downloader", version: "1" } } });
</script>"""

# What the page saves is watched rather than allowed to happen: the names come from the anchors the save makes, and
# the bytes from the object URL built for them.
_WATCH_SAVES = """
window.__saved = []; window.__size = 0; window.__type = "";
const __oc = URL.createObjectURL;
URL.createObjectURL = function (b) { window.__size = b.size; window.__type = b.type; return __oc.call(URL, b); };
const __ck = HTMLAnchorElement.prototype.click;
HTMLAnchorElement.prototype.click = function () {
  if (this.download) window.__saved.push(this.download); else __ck.call(this);
};
"""


def _widget_asks_to_save(tmp_path, page, ask):
    """Runs one widget that asks the host to save a file, and returns what the page was left holding."""
    httpd = _card_page(tmp_path, page, DOWNLOAD_WIDGET)
    try:
        page.eval(_WATCH_SAVES)
        command = "freehand mcp call widget charts '" + json.dumps({"ask": ask}) + "'"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        page.wait_for('document.querySelector("#input").value.includes("|")')
        caps, _, reply = page.eval("document.querySelector('#input').value").partition("|")
        return json.loads(page.eval("JSON.stringify({ caps: %s, reply: %s, saved: window.__saved,"
                                    " size: window.__size, type: window.__type })"
                                    % (json.dumps(caps), json.dumps(reply))))
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_widget_can_ask_for_the_file_it_made(tmp_path, isolated_home, page):
    """A view's own download button is only shown when the host says it can save, and the browser does the saving:
    the person keeps their own download place, and no path from the view reaches the disk. Needs a browser; no model
    is called, and nothing is written."""
    got = _widget_asks_to_save(tmp_path, page, "svg")
    assert got["caps"] == "true"
    assert got["reply"] == "saved"
    assert got["saved"] == ["diagram.svg"]
    assert (got["type"], got["size"]) == ("image/svg+xml", len("<svg></svg>"))


def test_a_widget_cannot_name_the_place_a_file_is_saved(tmp_path, isolated_home, page):
    """The name comes from a view nobody vouches for, so it is kept to a filename: an ask that names a path saves
    the file under a plain name and nowhere near the place it asked for. Needs a browser; nothing is written."""
    got = _widget_asks_to_save(tmp_path, page, "path")
    assert got["reply"] == "saved"
    assert got["saved"] == ["etcpassed"]
    assert got["size"] == 6


def test_a_widget_asked_to_save_a_file_it_did_not_send_is_told_so(tmp_path, isolated_home, page):
    """An ask that names a file but carries none of it is refused rather than saved as an empty file, and the error
    is what tells the view to say so to the person. Needs a browser; nothing is written."""
    got = _widget_asks_to_save(tmp_path, page, "empty")
    assert got["reply"] == "The widget asked to save a file it did not send."
    assert got["saved"] == []


# A view with its own "expand" control, as openflowkit's has: it asks the host for a size and is told the size it
# got, and it is told the size it is already in when it first asks what the host can do.
MODE_WIDGET = """<!doctype html><title>moder</title><script>
const post = (m) => window.parent.postMessage(m, "*");
let asked = "fullscreen";
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) {
    const ctx = (m.result || {}).hostContext || {};
    window.__start = String(ctx.displayMode) + "|" + JSON.stringify(Boolean(
      Array.isArray(ctx.availableDisplayModes) && ctx.availableDisplayModes.includes("fullscreen")));
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  } else if (m.method === "ui/notifications/tool-input") {
    const given = ((m.params || {}).arguments || {}).mode;
    if (typeof given === "string" && given) asked = given;
  } else if (m.method === "ui/notifications/tool-result") {
    post({ jsonrpc: "2.0", id: 8, method: "ui/request-display-mode", params: { mode: asked } });
  } else if (m.id === 8) {
    post({ jsonrpc: "2.0", id: 9, method: "ui/message", params: { role: "user", content: { text:
      window.__start + "|" + (m.error ? m.error.message : (m.result || {}).mode) } } });
    // What the view really does when its shape changes: measure itself, and report the height it now has. A host
    // that stamps that over the panel shrinks the widget to the bar it measured.
    post({ jsonrpc: "2.0", method: "ui/notifications/size-changed", params: { width: 900, height: 24 } });
    if (asked === "roundtrip") {
      post({ jsonrpc: "2.0", id: 10, method: "ui/request-display-mode", params: { mode: "inline" } });
    }
  } else if (m.id === 10) {
    post({ jsonrpc: "2.0", method: "ui/notifications/size-changed", params: { width: 900, height: 300 } });
    post({ jsonrpc: "2.0", id: 11, method: "ui/message", params: { role: "user", content: { text: "back" } } });
  }
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize", params: { protocolVersion: "2026-01-26",
  appCapabilities: { availableDisplayModes: ["inline", "fullscreen"] },
  appInfo: { name: "moder", version: "1" } } });
</script>"""


def _widget_asks_for_a_mode(tmp_path, page, mode, marker="|"):
    """Runs one widget that asks the host for a size, and returns what it was told with the frame's own measure."""
    httpd = _card_page(tmp_path, page, MODE_WIDGET)
    try:
        command = "freehand mcp call widget charts '" + json.dumps({"mode": mode}) + "'"
        output = "chart data\nmcp-ui: " + json.dumps({"server": "widget", "tool": "charts", "uri": URI})
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps(command), json.dumps(output)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")
        page.wait_for('document.querySelector("#input").value.includes(%s)' % json.dumps(marker))
        told = page.eval("document.querySelector('#input').value")
        measure = page.eval("JSON.stringify({ style: document.querySelector('.widget-frame').style.height,"
                            " height: Math.round(document.querySelector('.widget-frame')"
                            ".getBoundingClientRect().height), viewport: window.innerHeight })")
        return told, json.loads(measure)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_widget_can_ask_for_the_whole_screen_and_keep_what_it_was_showing(tmp_path, isolated_home, page):
    """A view that wants more room asks for it, and the frame is not moved: an iframe taken out of the document is a
    fresh document, so a widget that was mid-drawing would lose it. Needs a browser; no model is called."""
    told, measure = _widget_asks_for_a_mode(tmp_path, page, "fullscreen")
    # Told it starts inline, told fullscreen exists — which is what opens the view's own control — and gets it.
    assert told == 'inline|true|fullscreen'
    assert page.eval("Boolean(document.querySelector('.widget-card.widget-full'))") is True
    # The height the view reported for the card is not stamped over the panel. Doing so shrinks the widget to the bar
    # it measured, which is how an expanded diagram became unreadable.
    assert measure["style"] == ""
    assert measure["height"] > measure["viewport"] // 2
    # The same frame, not another one: the view's own work is still in it.
    page.eval("document.querySelector('.widget-frame').__still = 1")
    page.eval("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    assert page.eval("Boolean(document.querySelector('.widget-card.widget-full'))") is False
    assert page.eval("document.querySelector('.widget-frame').__still === 1")


def test_a_widget_that_comes_back_is_sized_by_the_card_again(tmp_path, isolated_home, page):
    """The height a view reports belongs to the card, so once the widget is back in it the view's next measurement is
    the one that stands. Needs a browser; no model is called."""
    told, measure = _widget_asks_for_a_mode(tmp_path, page, "roundtrip", marker="back")
    assert told == "back"
    assert page.eval("Boolean(document.querySelector('.widget-card.widget-full'))") is False
    assert measure["style"] == "300px"


def test_a_widget_is_told_when_the_size_it_asked_for_is_not_one_freehand_has(tmp_path, isolated_home, page):
    """A size the host cannot show would leave the view waiting on a room that never arrives, so it is told no.
    Needs a browser; no model is called."""
    told, _ = _widget_asks_for_a_mode(tmp_path, page, "theater")
    assert told == 'inline|true|theater is not a size Freehand can show'
    assert page.eval("Boolean(document.querySelector('.widget-card.widget-full'))") is False

# A view that holds the protocol's own schemas, and says what it was told about the host rather than assuming it.
SHAPES_WIDGET = """<!doctype html><title>shapes</title><script>
const post = (m) => window.parent.postMessage(m, "*");
window.addEventListener("message", (event) => {
  const m = event.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.id === 1 && m.result) {
    const r = m.result, caps = r.hostCapabilities || {};
    const tool = ((r.hostContext || {}).toolInfo || {}).tool || {};
    post({ jsonrpc: "2.0", id: 9, method: "ui/message", params: { role: "user", content: { text: JSON.stringify({
      openLinks: typeof caps.openLinks, downloadFile: typeof caps.downloadFile,
      inputSchema: typeof tool.inputSchema, schemaType: String((tool.inputSchema || {}).type || ""),
      name: String(tool.name || "") }) } } });
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  }
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize", params: { protocolVersion: "2026-01-26",
  appCapabilities: {}, appInfo: { name: "shapes-widget", version: "1" } } });
</script>"""


def test_a_view_is_told_the_hosts_capabilities_in_shapes_its_schemas_accept(tmp_path, isolated_home, page):
    """A view holding the protocol's schemas refuses an answer it cannot validate, whole: connect() fails before it
    can say it is ready, so the call's result never arrives and the card is left drawn and empty. Each capability
    and the tool's schema are therefore objects, never a boolean and never absent. Needs a browser; no model is
    called."""
    httpd = _card_page(tmp_path, page, SHAPES_WIDGET)
    try:
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps("freehand mcp call widget charts '{}'"), json.dumps(WIDGET_OUTPUT)))
        page.wait_for("Boolean(document.querySelector('.widget-card'))")
        page.eval("document.querySelector('.widget-card').open = true")
        page.wait_for('document.querySelector("#input").value.startsWith("{")')
        told = json.loads(page.eval("document.querySelector('#input').value"))
        # The schema's own `type` is read, so an empty object is refused too: it must say what it is.
        assert told == {"openLinks": "object", "downloadFile": "object", "inputSchema": "object",
                        "schemaType": "object", "name": "charts"}
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_widgets_card_is_quiet_until_it_is_asked_what_it_is(tmp_path, isolated_home, page):
    """The widget is what the room is for: the card is an info button and the frame, and the words naming the tool
    and offering the preview wait behind that button in one banner. A second widget brings the strip back, since
    then there is something to choose between. Needs a browser; no model is called."""
    httpd = _card_page(tmp_path, page)
    try:
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps("freehand mcp call widget charts '{}'"), json.dumps(WIDGET_OUTPUT)))
        page.wait_for("Boolean(document.querySelector('.widget-frame'))")     # mounted without being opened
        assert page.eval("document.querySelector('.widget-banner').hidden") is True
        assert page.eval("document.querySelector('.widget-strip').hidden") is True
        page.eval("document.querySelector('.widget-info').click()")
        assert page.eval("document.querySelector('.widget-banner').hidden") is False
        assert page.eval("document.querySelector('.widget-info').getAttribute('aria-expanded')") == "true"
        banner = page.eval("document.querySelector('.widget-banner').textContent")
        assert "charts" in banner and "widget" in banner and "Show in preview" in banner
        # Light yellow, in either theme: an aside, not more of the card.
        assert page.eval("getComputedStyle(document.querySelector('.widget-banner')).backgroundColor") \
            == "rgb(251, 243, 207)"
        page.eval("document.querySelector('.widget-info').click()")
        assert page.eval("document.querySelector('.widget-banner').hidden") is True
        assert page.eval("Boolean(document.querySelector('.widget-frame'))")   # the widget stayed put
        # A second widget in the turn: now the strip has something to choose between, so it comes back.
        page.eval("addWidget({ box: document.body, command: %s }, { output: %s })"
                  % (json.dumps("freehand mcp call widget charts '{}'"), json.dumps(WIDGET_OUTPUT)))
        page.wait_for("document.querySelectorAll('.widget-scrub').length === 2")
        assert page.eval("document.querySelector('.widget-strip').hidden") is False
    finally:
        httpd.shutdown()
        httpd.server_close()
