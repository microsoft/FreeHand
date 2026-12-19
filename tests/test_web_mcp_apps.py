"""The two web endpoints behind a widget: the resource that mints it on the previews origin, and the call a widget
asks for. Both are refused without the page's token, and a widget may only call the server it came from."""
from __future__ import annotations

import sys
from urllib.parse import quote, urlsplit

import pytest

from freehand import session
from test_mcp_apps import APPS_SERVER, HTML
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
