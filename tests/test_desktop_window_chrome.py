"""The desktop window on Windows: no title bar or menu bar, a strip of the page to drag it by, and Ctrl+= zooms in."""
from pathlib import Path
import shutil
import subprocess

import pytest

import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

chrome_page = e2e.chrome_page
client = wb.client

BOX = "(q) => { const r = document.querySelector(q).getBoundingClientRect(); return [r.left, r.top, r.width]; }"


def test_window_chrome_and_zoom_shortcuts():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, str(Path(__file__).with_name("desktop_window_chrome.js"))],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "ok\n"


def desktop(page, platform):
    page.call("Page.addScriptToEvaluateOnNewDocument", {"source":
        f"window.titleBars = []; window.freehandDesktop = {{platform: '{platform}', "
        "setTitleBar: (color) => titleBars.push(color)};"})


def settle(page):
    # the page's entrance and the drawer's opening move what is measured until they end
    page.eval("Promise.all(document.getAnimations().filter(a => a.playState === 'running' "
              "&& Number.isFinite(a.effect?.getComputedTiming().endTime))"
              ".map(a => a.finished.catch(() => {}))).then(() => true)")


@pytest.mark.parametrize("width", [1440, 1200, 700])
def test_windows_page_leaves_a_strip_for_the_window_buttons_and_dragging(client, chrome_page, width):
    page = chrome_page
    desktop(page, "win32")
    start(page, client, wb.create(client))
    page.set_viewport(width, 800)
    settle(page)
    assert page.eval("document.documentElement.classList.contains('win')")
    strip = page.eval("(() => { const s = getComputedStyle(document.querySelector('.window-drag')); "
                      "const r = document.querySelector('.window-drag').getBoundingClientRect(); "
                      "return [r.left, r.top, r.width, r.height, s.pointerEvents, s.webkitAppRegion]; })()")
    assert strip[:5] == [0, 0, width, 32, "none"]
    assert strip[5] in ("drag", None)                      # a browser that is not a window frame may not report it
    # the conversation and the drawer start below the strip, where the window's buttons are; the sidebar runs up
    assert page.eval(f"({BOX})('main')")[1] == 32
    assert page.eval(f"({BOX})('#head')")[1] == 32
    page.eval("freehandWorkbench.open('files')")
    page.wait_for("!$('drawer').hidden")
    settle(page)
    assert page.eval(f"({BOX})('#drawer')")[1] == 32
    if width >= 1321:
        assert page.eval(f"({BOX})('#side')")[:2] == [0, 0]
        assert page.eval(f"({BOX})('.brand')")[1] == 40
        assert page.eval(f"({BOX})('main')")[0] == page.eval(f"({BOX})('#side')")[2]
    else:
        assert page.eval(f"({BOX})('main')")[0] == 0
    # nothing under the strip takes a click meant for the page, and an open dialog is not dragged by
    page.eval("void confirmDialog('Delete?', 'Keep this confirmation', 'Delete')")
    page.wait_for("Boolean(document.querySelector('dialog[open]'))")
    assert page.eval("getComputedStyle(document.querySelector('.window-drag')).webkitAppRegion") in ("no-drag", None)
    assert not page.exceptions


def test_windows_window_buttons_follow_the_page_theme(client, chrome_page):
    page = chrome_page
    desktop(page, "win32")
    start(page, client, wb.create(client))
    # read in the same task as the change: the session's own state arrives later and applies its theme again
    assert page.eval("applyTheme('dark'), titleBars.at(-1)") == "#ededef"
    assert page.eval("applyTheme('light'), titleBars.at(-1)") == "#18181b"


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_other_desktops_keep_their_layout(client, chrome_page, platform):
    page = chrome_page
    desktop(page, platform)
    start(page, client, wb.create(client))
    page.set_viewport(1440, 800)
    assert page.eval("!document.documentElement.classList.contains('win') && titleBars.length === 0")
    assert page.eval("getComputedStyle(document.querySelector('.window-drag')).display") == "none"
    assert page.eval(f"({BOX})('main')")[1] == 0 and page.eval(f"({BOX})('#side')")[1] == 0
