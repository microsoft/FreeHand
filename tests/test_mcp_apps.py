"""MCP Apps (SEP-1865): the capability a client declares, the UI metadata it keeps, the resource reader, and the
marker a call prints. Against fake servers; no real API is called."""
from __future__ import annotations

import json
import sys

import pytest

from freehand import cli, mcp, session

HTML = "<!doctype html><title>charts</title><p>" + ("x" * 40) + "</p>"

# A widget that speaks the bridge protocol: it introduces itself, waits for the host, and only then asks the host
# to resize it and to put a message in the person's box. Nothing else about a mounted widget is visible from the
# page — the view is on another origin — so these two effects are what a test can see.
HANDSHAKE = """<!doctype html><title>charts</title><p id="out">waiting</p><script>
const post = (message) => window.parent.postMessage(message, "*");
window.addEventListener("message", (event) => {
  const message = event.data;
  if (!message || message.jsonrpc !== "2.0") return;
  if (message.id === 1 && message.result) {
    // The host's answer to our initialize, matched by id: a reply carries no method. Only now may the widget
    // speak, and it says so with `initialized`.
    post({ jsonrpc: "2.0", method: "ui/notifications/initialized" });
  } else if (message.method === "ui/notifications/tool-input") {
    document.getElementById("out").textContent = "input " + String(message.params.arguments.range || "");
  } else if (message.method === "ui/notifications/tool-result") {
    // Only after the host has said it is ready: what came before this point is the host's silence, and a widget
    // that speaks first is a widget the host never answered.
    post({ jsonrpc: "2.0", id: 2, method: "ui/message",
      params: { role: "user", content: { text: "Explain this chart." } } });
    post({ jsonrpc: "2.0", method: "ui/notifications/size-changed", params: { height: 190 } });
  }
  document.getElementById("out").textContent = String(message.method || "reply");
});
post({ jsonrpc: "2.0", id: 1, method: "ui/initialize",
  params: { protocolVersion: "2026-01-26", appCapabilities: {}, appInfo: { name: "test-widget", version: "1" } } });
</script>"""

# A server that answers the extension: a tool with a UI resource, one without, and a resource to read.
APPS_SERVER = r'''
import json, sys

UI = {"resourceUri": "ui://charts/main",
      "csp": {"connectDomains": ["https://api.example.com"], "resourceDomains": ["https://cdn.example.com"]}}
HTML = %r

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "protocolVersion": params["protocolVersion"], "serverInfo": {"name": "widget", "version": "1"},
            "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/ui": {}}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "charts", "description": "Draw it.", "inputSchema": {"type": "object"}, "_meta": {"ui": UI}},
            {"name": "plain", "description": "Plain.", "inputSchema": {"type": "object"}}]}})
    elif method == "resources/read":
        uri = params.get("uri")
        if uri == "ui://charts/main":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
                {"uri": uri, "mimeType": "text/html;profile=mcp-app", "text": HTML, "_meta": {"ui": UI}}]}})
        elif uri == "notes://today":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
                {"uri": uri, "mimeType": "text/plain", "text": "one note"}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32002, "message": "no such resource"}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "content": [{"type": "text", "text": "chart data for " + str(params.get("name"))}]}})
'''

# A server that has never heard of the extension, and a tool that declares nothing.
PLAIN_SERVER = r'''
import json, sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": m["params"]["protocolVersion"],
              "serverInfo": {"name": "plain", "version": "1"}, "capabilities": {"tools": {}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "plain", "description": "Plain.", "inputSchema": {"type": "object"}}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": "plain data"}]}})
'''


# A server that speaks the extension on its tools but never acknowledges it in its initialize answer — the shape
# real servers ship with. What its tools declare is what a call goes by.
NOACK_SERVER = r'''
import json, sys

UI = {"resourceUri": "ui://charts/main"}
HTML = %r

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "protocolVersion": params["protocolVersion"], "serverInfo": {"name": "noack", "version": "1"},
            "capabilities": {"tools": {}, "resources": {}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "charts", "description": "Draw it.", "inputSchema": {"type": "object"}, "_meta": {"ui": UI}}]}})
    elif method == "resources/read":
        if params.get("uri") == "ui://charts/main":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
                {"uri": "ui://charts/main", "mimeType": "text/html;profile=mcp-app", "text": HTML}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32002, "message": "no such resource"}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "content": [{"type": "text", "text": "chart data"}]}})
'''

# A server with no tool listing to answer: its calls stand, and only the marker is lost.
NOLIST_SERVER = r'''
import json, sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": m["params"]["protocolVersion"],
              "serverInfo": {"name": "nolist", "version": "1"}, "capabilities": {"tools": {}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "not supported"}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": "some data"}]}})
'''


def add_server(tmp_path, capsys, name, script):
    path = tmp_path / f"{name}_server.py"
    path.write_text(script % HTML if "%r" in script else script)
    assert cli.main(["mcp", "add", name, "--", sys.executable, str(path)]) == 0
    capsys.readouterr()                            # the "Added …" line is not part of what a test asserts on
    return path


def test_the_capability_is_declared_under_extensions_and_a_server_that_ignores_it_still_works(
        tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    add_server(tmp_path, capsys, "plainco", PLAIN_SERVER)
    assert cli.main(["mcp", "tools", "widget"]) == 0
    assert capsys.readouterr().out == "charts  Draw it.\nplain  Plain.\n"

    # the plain server's listing is what it always was, and calling it says nothing about a UI
    assert cli.main(["mcp", "tools", "plainco", "plain"]) == 0
    assert capsys.readouterr().out == "plain\nPlain.\n\nInput schema:\n{\n \"type\": \"object\"\n}\n"
    assert cli.main(["mcp", "call", "plainco", "plain"]) == 0
    assert capsys.readouterr().out == "plain data\n"

    # a client that heard nothing back still reads the listing: the ack decides nothing about an answer, and a
    # tool that declares no UI leaves a call silent whatever the server acknowledged
    spec = session.load_settings()["mcp_servers"]["widget"]
    with mcp.open_client("widget", spec) as client:
        assert client.ui is True
        assert mcp.call_ui(client, "plain", {"content": []}) == {}
    spec = session.load_settings()["mcp_servers"]["plainco"]
    with mcp.open_client("plainco", spec) as client:
        assert client.ui is False
        assert mcp.call_ui(client, "plain", {"content": []}) == {}


def test_a_tool_that_declares_a_resource_shows_it_and_the_domains_it_named(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    assert cli.main(["mcp", "tools", "widget", "charts"]) == 0
    out = capsys.readouterr().out
    assert "UI resource: ui://charts/main" in out
    assert "CSP domains — connect: https://api.example.com; resource: https://cdn.example.com" in out
    assert "Draw it." in out and '"type": "object"' in out


def test_a_resource_is_read_by_uri_from_the_named_server_only(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    assert cli.main(["mcp", "read-resource", "widget", "notes://today"]) == 0
    out = capsys.readouterr().out
    assert "one note" in out and "(text/plain)" in out

    assert cli.main(["mcp", "read-resource", "widget", "ui://nope"]) == 1
    assert "widget: no such resource" in capsys.readouterr().err
    assert cli.main(["mcp", "read-resource", "nosuch", "notes://today"]) == 2


def test_a_ui_resource_reports_what_it_is_and_gives_its_markup_only_to_a_file(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    assert cli.main(["mcp", "read-resource", "widget", "ui://charts/main"]) == 0
    out = capsys.readouterr().out
    assert f"UI resource ui://charts/main: {len(HTML):,} bytes, text/html;profile=mcp-app." in out
    assert "<!doctype html>" not in out

    target = tmp_path / "widget.html"
    assert cli.main(["mcp", "read-resource", "widget", "ui://charts/main", "--out", str(target)]) == 0
    assert target.read_text() == HTML
    assert "Wrote" in capsys.readouterr().out


def test_a_resource_past_the_ceiling_says_what_the_ceiling_is(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    session.save_setting("mcp_app_max_bytes", 16)
    assert cli.main(["mcp", "read-resource", "widget", "ui://charts/main"]) == 1
    err = capsys.readouterr().err
    assert "past the 16-byte ceiling" in err and "mcp_app_max_bytes" in err
    assert mcp.DEFAULT_APP_MAX == 15_000_000 and mcp.app_max_bytes() == 16
    session.save_setting("mcp_app_max_bytes", 0)
    assert mcp.app_max_bytes() == mcp.DEFAULT_APP_MAX          # not a number worth having falls back


def test_a_call_ends_with_the_marker_and_json_carries_the_same_fields(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", APPS_SERVER)
    assert cli.main(["mcp", "call", "widget", "charts"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "chart data for charts"
    assert lines[-1] == ('mcp-ui: {"server": "widget", "tool": "charts", "uri": "ui://charts/main"}')

    assert cli.main(["mcp", "call", "widget", "charts", "--json"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["server"] == "widget" and envelope["tool"] == "charts"
    assert envelope["ui"]["resourceUri"] == "ui://charts/main"
    assert envelope["isError"] is False

    assert cli.main(["mcp", "call", "widget", "plain"]) == 0
    assert capsys.readouterr().out.strip() == "chart data for plain"        # no marker, no UI
    assert cli.main(["mcp", "call", "widget", "plain", "--json"]) == 0
    assert "ui" not in json.loads(capsys.readouterr().out)


def test_a_server_that_declares_a_resource_without_acking_the_extension_still_gets_the_marker(tmp_path, capsys):
    add_server(tmp_path, capsys, "noack", NOACK_SERVER)
    spec = session.load_settings()["mcp_servers"]["noack"]
    with mcp.open_client("noack", spec) as client:
        assert client.ui is False                          # the initialize answer never mentions the extension
    assert cli.main(["mcp", "call", "noack", "charts"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "chart data"
    assert lines[-1] == ('mcp-ui: {"server": "noack", "tool": "charts", "uri": "ui://charts/main"}')

    assert cli.main(["mcp", "call", "noack", "charts", "--json"]) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["ui"]["resourceUri"] == "ui://charts/main"
    assert envelope["isError"] is False

    # the document the marker names is served whole, ack or no ack
    assert cli.main(["mcp", "read-resource", "noack", "ui://charts/main"]) == 0
    out = capsys.readouterr().out
    assert f"UI resource ui://charts/main: {len(HTML):,} bytes, text/html;profile=mcp-app." in out


def test_a_server_that_refuses_the_tool_listing_keeps_its_call_and_loses_only_the_marker(tmp_path, capsys):
    add_server(tmp_path, capsys, "nolist", NOLIST_SERVER)
    assert cli.main(["mcp", "call", "nolist", "anything"]) == 0
    assert capsys.readouterr().out.strip() == "some data"        # no marker, and the call stands


# A server whose tool answers with structured content the text does not carry: the shape a widget renders from.
ANSWER_SERVER = r'''
import json, sys

UI = {"resourceUri": "ui://charts/main"}
HTML = %r

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "protocolVersion": params["protocolVersion"], "serverInfo": {"name": "widget", "version": "1"},
            "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/ui": {}}}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
            {"name": "draw", "description": "Draw.", "inputSchema": {"type": "object"}, "_meta": {"ui": UI}}]}})
    elif method == "resources/read":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"contents": [
            {"uri": "ui://charts/main", "mimeType": "text/html;profile=mcp-app", "text": HTML, "_meta": {"ui": UI}}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {
            "content": [{"type": "text", "text": "3 nodes"}],
            "structuredContent": {"nodes": 3, "connectors": 2, "svg": "<svg></svg>"}}})
'''


def test_a_widget_answer_is_kept_aside_under_a_grant_and_off_the_model_page(tmp_path, capsys):
    """A view renders from structured content. Printing it would put the payload in the turn it is meant to fetch
    back out of, so the call keeps it aside and the marker carries only the grant."""
    add_server(tmp_path, capsys, "widget", ANSWER_SERVER)
    assert cli.main(["mcp", "call", "widget", "draw"]) == 0
    out = capsys.readouterr().out
    printed, marker = out.splitlines()[0], out.splitlines()[-1]
    assert printed == "3 nodes"
    assert "<svg>" not in out and "structuredContent" not in out      # the payload never reached the model's turn
    found = json.loads(marker[len("mcp-ui: "):])
    grant = found["answer"]
    assert found["uri"] == "ui://charts/main" and mcp.GRANT_RE.fullmatch(grant)
    assert mcp.read_answer(grant) == json.dumps({"nodes": 3, "connectors": 2, "svg": "<svg></svg>"})


def test_a_grant_reaches_only_the_file_it_names(tmp_path):
    """The grant is the whole of the name, so nothing a page or a server supplies can aim the reader elsewhere."""
    grant = mcp.write_answer({"structuredContent": {"nodes": 1}})
    assert grant and mcp.read_answer(grant)
    for bad in ("", "../../etc/passwd", "a" * 20, grant[:8], grant + "/../x", "x" * 33):
        assert mcp.read_answer(bad) is None, bad
    assert mcp.read_answer(None) is None


def test_an_answer_too_large_to_show_is_not_kept_aside(tmp_path, capsys):
    add_server(tmp_path, capsys, "widget", ANSWER_SERVER)
    session.save_setting("mcp_app_max_bytes", 8)
    assert cli.main(["mcp", "call", "widget", "draw"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "answer" not in lines[-1]                     # nothing to fetch: the text is the only hold there is
    session.save_setting("mcp_app_max_bytes", None)

@pytest.fixture(autouse=True)
def _answers_here(tmp_path, monkeypatch):
    """Answers wait in a temporary directory the OS reclaims; a test's own stay in its own, not the shared one."""
    monkeypatch.setattr(mcp, "ANSWER_SUBDIR", str(tmp_path / "answers"))
