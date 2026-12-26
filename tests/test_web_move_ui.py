"""The page's Move to project…: a conversation re-homed from its own menu, a project's from the project's."""
from __future__ import annotations

import json
import threading

import pytest

import test_web_e2e as e2e
from browser_ui import click
from freehand import server, session


@pytest.fixture()
def page(tmp_path, isolated_home, chrome_binary):
    work = tmp_path / "projects"
    (work / "proj-a").mkdir(parents=True)
    (work / "proj-b").mkdir()
    # two conversations of proj-a, each one the sidebar lists
    ids = []
    for _ in range(2):
        d = session.create(work / "proj-a", interactive=True)
        (d / "messages.json").write_text(json.dumps([{"time": 1000.0}]), encoding="utf-8")
        ids.append(d.name)
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        p = e2e.CDPPage(chrome_binary)
        p.navigate(server.address(httpd, hub))
        p.wait_for("Boolean(view.overview) && document.querySelector('#log .welcome') !== null")
        yield p, ids
        assert not p.exceptions
    finally:
        p.close()
        httpd.shutdown()
        httpd.server_close()


def hover(page, js):
    """Put the pointer where *js* finds a node: the rows keep their own buttons under it, as they do for the
    person, and a click on one only reaches it while it shows."""
    point = page.eval("""(() => {
      const node = """ + js + """;
      if (!node) return null;
      const r = node.getBoundingClientRect();
      return [r.x + r.width / 2, r.y + r.height / 2];
    })()""")
    assert point, "Nothing to hover over"
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point[0], "y": point[1]})


def pick(page, label):
    """Press the menu item named *label*."""
    page.eval("[...document.querySelectorAll('.pop button')]"
              ".find((b) => b.textContent.trim() === " + json.dumps(label) + ").click()")


def choose_dialog_folder(page, name):
    """Walk the open picker into the folder named, as its list shows it: the list is read from the server, so
    it is waited for before one of its folders is pressed."""
    page.wait_for("[...dialog.querySelectorAll('.choices button.folder')].some((b) => b.textContent === "
                  + json.dumps(name) + ")")
    page.eval("[...dialog.querySelectorAll('.choices button.folder')]"
              ".find((b) => b.textContent === " + json.dumps(name) + ").click()")
    page.wait_for("dialog.querySelector('input').value.endsWith(" + json.dumps("/" + name) + ")")


def test_a_conversation_moves_from_its_menu(page, tmp_path):
    p, (moved, stayed) = page
    work = str(tmp_path / "projects")
    dst = json.dumps(work + "/proj-b")
    button = "[data-menu='session:" + moved + "']"
    hover(p, f"document.querySelector({json.dumps(button)}).parentElement")
    click(p, button)
    p.wait_for("document.querySelector('.pop') !== null")
    pick(p, "Move to project…")
    p.wait_for("dialog.open && dialog.querySelector('h2').textContent === 'Move to project…'")
    choose_dialog_folder(p, "projects")
    choose_dialog_folder(p, "proj-b")
    click(p, "dialog .row .btn.ink")
    # the sidebar re-homes it: the row now sits under proj-b, and proj-a keeps the one that stayed
    p.wait_for(f"view.overview.projects.some((q) => q.path === {dst}"
               f" && q.sessions.some((s) => s.id === {json.dumps(moved)}))")
    assert p.eval(f"view.overview.projects.find((q) => q.path === {dst}).sessions.map((s) => s.id)") == [moved]
    assert p.eval("view.overview.projects.find((q) => q.path.endsWith('/proj-a')).sessions.map((s) => s.id)") \
        == [stayed]


def test_a_project_moves_with_its_conversations(page, tmp_path):
    p, ids = page
    work = str(tmp_path / "projects")
    dst = json.dumps(work + "/proj-b")
    button = '[data-menu="project:' + work + "/proj-a" + '"]'   # the path as the sidebar holds it, unquoted
    hover(p, f"document.querySelector({json.dumps(button)}).closest('.proj-head')")
    click(p, button)
    p.wait_for("document.querySelector('.pop') !== null")
    pick(p, "Move all to project…")
    p.wait_for("dialog.open && dialog.querySelector('h2').textContent === 'Move all to project…'")
    # the picker opens in proj-a, which holds no folders: up, then into proj-b
    p.wait_for("dialog.querySelector('.choices button.up') !== null")
    click(p, "dialog .choices button.up")
    choose_dialog_folder(p, "proj-b")
    click(p, "dialog .row .btn.ink")
    p.wait_for(f"view.overview.projects.some((q) => q.path === {dst} && q.sessions.length === 2)")
    # the order within a project is by last message, and both were sent at the same moment: the set is what moved
    assert sorted(p.eval(f"view.overview.projects.find((q) => q.path === {dst}).sessions.map((s) => s.id)")) \
        == sorted(ids)
    assert p.eval("view.overview.projects.some((q) => q.path.endsWith('/proj-a'))") is False
