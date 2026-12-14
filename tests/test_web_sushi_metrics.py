"""Server metrics reach the real browser on wide and narrow windows."""
import json

from browser_ui import review_screenshots
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


def test_context_and_server_rates_are_visible(client, chrome_page):
    sid = wb.create(client)
    controller = client.hub.controller(sid)
    start(chrome_page, client, sid)
    review_screenshots(chrome_page, "sushi-before")
    controller.agent.cfg["context_window"] = 192000
    controller.agent.meta.update(last_context_tokens=48000, performance={"generation_tps": 30, "prefill_tps": 2000})
    state = controller.state()
    assert state["performance"] == {"generation_tps": 30, "prefill_tps": 2000}
    chrome_page.eval("setState(" + json.dumps(state) + ")")
    chrome_page.wait_for("document.querySelector('#hint').textContent.includes('prefill 2000.0 tok/s')")
    text = chrome_page.eval("document.querySelector('#hint').textContent")
    assert "48.0K / 192K context" in text
    assert "gen 30.0 tok/s" in text
    review_screenshots(chrome_page, "sushi-after")
    chrome_page.set_viewport(390, 844)
    chrome_page.wait_for("document.querySelector('.session-metrics').checkVisibility()")
    assert chrome_page.eval("document.documentElement.scrollWidth <= innerWidth")
    review_screenshots(chrome_page, "sushi-mobile")
    assert not chrome_page.exceptions
