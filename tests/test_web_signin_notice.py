"""Sign-in feedback must be visible even when the action is at the bottom of a short Settings page."""
from __future__ import annotations

import pytest

from freehand.server import ApiError
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


@pytest.mark.parametrize("immediate", [False, True])
def test_signin_notice_scrolls_into_view(client, chrome_page, monkeypatch, immediate):
    def login():
        if immediate:
            raise ApiError(400, "Sign-in unavailable")
        return {"url": "https://example.invalid/login"}

    monkeypatch.setattr(client.hub, "sign_in", login)
    page = chrome_page
    page.set_viewport(420, 480)
    start(page, client, wb.create(client))
    page.eval("window.open = () => null; void openSettings('account', 'chatgpt')")
    button = "document.querySelector('.models-simple .settings-actions button.ink')"
    page.wait_for(f"Boolean({button})")
    scroll = "document.querySelector('.settings-page').scrollTop = 10000"
    page.eval(scroll)
    page.wait_for("document.querySelector('.settings-page').scrollTop > 0")
    page.eval(button + ".click()")
    visible = """(() => {
      const pane = document.querySelector('.settings-page'), box = pane.getBoundingClientRect();
      const node = pane.querySelector('.signin-notice a, .signin-notice .wb-error');
      const rect = node.getBoundingClientRect();
      return rect.height > 0 && rect.top >= box.top && rect.bottom <= box.bottom;
    })()"""
    if not immediate:
        page.wait_for("Boolean(document.querySelector('.signin-notice a'))")
        assert page.eval(visible)
        # The user can scroll away again while the browser is open.
        page.eval(scroll)
        client.hub.signin = {"error": "Sign-in declined"}
    page.wait_for("Boolean(document.querySelector('.signin-notice[role=alert]'))")
    assert page.eval(visible)
    assert page.eval("document.querySelector('.signin-notice').getBoundingClientRect().bottom < "
                     "document.querySelector('.models-hero').getBoundingClientRect().top")
    assert not page.exceptions
