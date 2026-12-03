"""A connection serves its kept model list, and a model ID shared by two connections is marked once."""
from __future__ import annotations

from freehand import connections
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


def two_connections(client):
    a = connections.mutate({"operation": "save", "name": "Alpha", "default": True, "config": {
        "provider": "openai-chat", "api_base": "https://alpha.example/v1", "model": "same-model",
        "models": ["same-model", "alpha-only"]}})
    b = connections.mutate({"operation": "save", "name": "Beta", "config": {
        "provider": "openai-chat", "api_base": "https://beta.example/v1", "model": "same-model",
        "models": ["same-model", "beta-only"]}})
    return a["id"], b["id"]


def open_picker(page):
    page.eval("document.getElementById('model').click()")
    page.wait_for("Boolean(document.querySelector('.pop.models .model-list'))")


def rows(page):
    return page.eval("""[...document.querySelectorAll('.pop.models .model-list button')].map(b => ({
      name: b.querySelector('.name')?.textContent.trim() || b.textContent.trim(),
      mark: b.classList.contains("current"),
      source: b.querySelector('.source')?.textContent || ''}))""")


def test_picker_opens_from_saved_lists_and_marks_only_the_active_connection(client, chrome_page, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("opening the picker must not fetch models")
    monkeypatch.setattr("freehand.ui.list_models", boom)
    monkeypatch.setattr("freehand.ui.models_now", boom)
    two_connections(client)
    start(chrome_page, client, wb.create(client))
    open_picker(chrome_page)
    # the grouped list arrives after the picker opens, from the saved lists alone
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 4", timeout=5)
    got = rows(chrome_page)
    assert got, "the picker listed nothing"
    titles = " ".join(r["name"] for r in got)
    # both connections' saved lists are offered, with no network call
    for expected in ("Same Model", "Alpha Only", "Beta Only"):
        assert expected in titles, (expected, got)
    # the shared ID is shown once per connection but marked once, on the active connection
    shared = [r for r in got if r["name"] == "Same Model"]
    assert len(shared) == 2, shared
    assert sum(1 for r in shared if r["mark"]) == 1, shared
    assert [r for r in shared if r["mark"]][0]["source"] == "in use", shared
