"""The real browser asks where the sign-in may be kept, then shows a Copilot device code; no API key is asked for."""
from __future__ import annotations

import threading

import pytest

from freehand.runtime import copilot
import test_connections as connections
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


def test_copilot_signin_missing_sdk_is_visible(client, chrome_page, monkeypatch):
    monkeypatch.setattr(copilot, "available", lambda: False)
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("void openSettings('account', 'copilot')")
    page.wait_for("Boolean(document.querySelector('.models-simple'))")
    sign_in = "[...document.querySelectorAll('button')].find(b => b.textContent.includes('Sign in with GitHub'))"
    page.wait_for(f"Boolean({sign_in})")
    page.eval(sign_in + ".click()")
    page.wait_for("Boolean(document.querySelector('.models-simple [role=alert]'))")
    alert = page.eval("document.querySelector('.models-simple [role=alert]')?.textContent")
    assert "Install Copilot support" in alert
    page.wait_for(f"!{sign_in}.disabled")
    page.eval(sign_in + ".click()")
    page.wait_for(f"!{sign_in}.disabled")
    assert page.eval("document.querySelectorAll('.models-simple [role=alert]').length") == 1
    assert not page.exceptions


@pytest.mark.parametrize("first, other", [("chatgpt", "copilot"), ("copilot", "chatgpt")])
def test_form_ignores_signin_from_the_other_service(client, chrome_page, monkeypatch, first, other):
    page = chrome_page
    start(page, client, wb.create(client))
    before = connections.state(client)
    monkeypatch.setattr(client.hub, "sign_in", lambda: {"service": None, "done": False})
    monkeypatch.setattr(client.hub, "sign_in_copilot", lambda agreed: {"service": "copilot", "done": False})
    page.eval(f"void openSettings('account', '{first}')")
    page.wait_for("Boolean(document.querySelector('.models-simple button.ink'))")
    page.eval("window.loginButton = document.querySelector('.models-simple button.ink'); loginButton.click()")
    page.wait_for("Boolean(document.querySelector('.signin-notice'))")
    # The settings endpoint now describes the service chosen in another form.
    client.hub.signin = {"service": "copilot" if other == "copilot" else None, "done": True}
    page.wait_for("!loginButton.disabled")
    assert page.eval("loginButton.isConnected && !document.querySelector('.signin-notice')")
    assert connections.state(client) == before
    assert not page.exceptions


def test_copilot_device_login_adds_connection_in_browser(client, chrome_page, monkeypatch):
    finish = threading.Event()
    monkeypatch.setattr(copilot, "available", lambda: True)
    started = []
    def invoke(operation, *, notify=None, timeout=300, data=None):
        status = {"authenticated": True, "login": "octocat"}
        if operation == "login":
            started.append(data)
            notify({"login": {"url": "https://github.com/login/device", "code": "TEST-CODE"}})
            assert finish.wait(15)
            copilot.remember(status)
            return status
        return {"status": status, "models": [{"slug": "test-model", "name": "Test"}]}
    monkeypatch.setattr(copilot, "invoke", invoke)
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("window.open = () => null; void openSettings('account', 'copilot')")
    page.wait_for("Boolean(document.querySelector('.models-simple'))")
    page.wait_for("[...document.querySelectorAll('button')].some(b => b.textContent.includes('Sign in with GitHub'))")
    assert not page.eval("Boolean(document.querySelector('.models-simple input[type=password]'))")
    sign_in = "[...document.querySelectorAll('button')].find(b => b.textContent.includes('Sign in with GitHub'))"
    page.eval(sign_in + ".click()")
    # Issue #344: the storage question comes first; cancelling it starts no sign-in and leaves no device code.
    consent = "document.querySelector('.models-simple .signin-consent')"
    page.wait_for(f"{consent}?.textContent.includes('copilot-sdk')")
    assert "keychain turned off" in page.eval(consent + ".textContent")
    page.eval(f"[...{consent}.querySelectorAll('button')].find(b => b.textContent === 'Cancel').click()")
    page.wait_for(f"!{consent}")
    assert not page.eval(sign_in + ".disabled")
    assert not started and not page.eval("Boolean(document.querySelector('.models-simple [role=status]'))")
    page.eval(sign_in + ".click()")
    page.wait_for(f"Boolean({consent})")
    page.eval(f"[...{consent}.querySelectorAll('button')].find(b => b.textContent === 'Continue').click()")
    try:
        page.wait_for("document.querySelector('.models-simple [role=status]')?.textContent.includes('TEST-CODE')")
        href = page.eval("document.querySelector('.models-simple [role=status] a').href")
        assert href == "https://github.com/login/device"
        # A second confirmation used to start a second poller for the same SDK login (#1232).
        assert page.eval(sign_in + ".disabled")
        page.eval(sign_in + ".click()")
        assert started == [{"allow_plaintext": True}] and not page.eval(f"Boolean({consent})")
    finally:
        finish.set()
    page.wait_for("[...document.querySelectorAll('.model-conn')].some(e => e.textContent.includes('GitHub Copilot'))")
    assert client.hub.settings(None)["provider"] == "copilot"
    profiles = wb.get(client, "connections")[1]["items"]
    assert [p["name"] for p in profiles if p["config"].get("provider") == "copilot"] == ["GitHub Copilot"]
    page.eval("[...document.querySelectorAll('button')].find(b => b.textContent === 'Add connection').click()")
    page.wait_for("Boolean(document.querySelector('.service-tile[data-service=chatgpt]'))")
    page.eval("document.querySelector('.service-tile[data-service=chatgpt]').click()")
    page.wait_for("[...document.querySelectorAll('button')].some(b => b.textContent === 'Sign in with ChatGPT')")
    assert not page.exceptions


def test_pending_copilot_failure_allows_retry(client, chrome_page, monkeypatch):
    def fail(allow_plaintext=False):
        return {"error": "Device code expired"} if allow_plaintext else {"consent": "test"}

    monkeypatch.setattr(client.hub, "sign_in_copilot", fail)
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("void openSettings('account', 'copilot')")
    start_button = "document.querySelector('.models-simple .settings-actions button.ink')"
    confirm = "document.querySelector('.signin-consent button.ink')"
    page.wait_for(f"Boolean({start_button})")
    page.eval(start_button + ".click()")
    page.wait_for(f"Boolean({confirm})")
    page.eval(confirm + ".click()")
    page.wait_for("document.querySelector('.signin-notice[role=alert]')?.textContent.includes('expired')")
    page.wait_for(f"!{start_button}.disabled")
    page.eval(start_button + ".click()")
    page.wait_for(f"Boolean({confirm})")
    assert not page.eval("Boolean(document.querySelector('.signin-notice'))")
    assert not page.exceptions
