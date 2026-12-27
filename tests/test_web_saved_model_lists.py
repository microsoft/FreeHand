"""A connection's saved model list: Settings → Models edits it without discovery, and the composer pickers
offer exactly the saved list. Real Chrome; no model APIs are called."""
from __future__ import annotations

import json
import time

import pytest

from freehand import session, ui
import test_connections as conn
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page
ROWS = "[...document.querySelectorAll('.pop.models .model-list button')].map(b => b.title)"


@pytest.fixture(autouse=True)
def no_page_exceptions(chrome_page):
    yield chrome_page
    assert not chrome_page.exceptions, chrome_page.exceptions


@pytest.fixture(autouse=True)
def offline_discovery(monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])


def save_list(client, cid, names):
    status, data = wb.post(client, "connection", operation="models", id=cid, models=names)
    assert status == 200, data
    return data


def open_models(page):
    page.eval("void openSettings('account')")
    page.wait_for("Boolean(document.querySelector('[data-section=models] .model-conn'))")


def open_connection(page, cid):
    page.eval(f"document.querySelector('[data-connection={json.dumps(cid)}]').click()")
    page.wait_for(f"document.querySelector('.model-conn[data-connection={json.dumps(cid)}]')?.classList"
                  ".contains('open') && Boolean(document.querySelector('.model-list-card'))")


MODES = "[...document.querySelectorAll('.model-list-mode button')]"
STATUS = "document.querySelector('.model-list-status')?.textContent"


def choose_mode(page, label):
    page.eval(f"{MODES}.find(b => b.textContent === {json.dumps(label)}).click()")
    page.wait_for(f"{MODES}.find(b => b.textContent === {json.dumps(label)}).classList.contains('on')")


def rows(page):
    return page.eval("[...document.querySelectorAll('.model-row[data-name]')].map(r => "
                     "[r.dataset.name, r.querySelector('.switch').getAttribute('aria-checked') === 'true'])")


def switch_of(name):
    return ("[...document.querySelectorAll('.model-row[data-name]')]"
            f".find(r => r.dataset.name === {json.dumps(name)}).querySelector('.switch')")


def search(page, text):
    page.eval("(() => { const box = document.querySelector('.model-list-tools input'); box.focus(); "
              f"box.value = {json.dumps(text)}; box.dispatchEvent(new Event('input', {{bubbles: true}})); }})()")


def press_enter(page):
    page.eval("document.querySelector('.model-list-tools input').dispatchEvent("
              "new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}))")


def wait_saved(cid, names):
    """What the settings file holds for the connection: a change in the card applies without a save step."""
    deadline = time.time() + 10
    while time.time() < deadline and session.read_settings()["connections"][cid].get("models") != names:
        time.sleep(0.05)
    assert session.read_settings()["connections"][cid].get("models") == names


def test_choosing_starts_from_the_model_in_use_and_each_change_applies_at_once(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["svc-a", "svc-b"])
    cid = conn.add(client, name="Hand", config={"provider": "openai-chat", "auth": "none", "model": "hand-typed",
                                                "api_base": "http://localhost:9000/v1"}, default=True)
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent.includes('2 models found')")
    # nothing chosen: the card says the picker follows the service, and shows no list to mistake for a choice
    assert chrome_page.eval(f"{MODES}.map(b => [b.textContent, b.classList.contains('on')])") == [
        ["All from the service", True], ["Only chosen", False]]
    chrome_page.wait_for(f"{STATUS}.includes('2 right now')")
    assert rows(chrome_page) == []
    assert chrome_page.eval("document.querySelector('.model-list').hidden "
                            "&& document.querySelector('.model-list-tools').hidden")
    # choosing starts from the model in use, which stays on; what the service offers is there to turn on
    choose_mode(chrome_page, "Only chosen")
    wait_saved(cid, ["hand-typed"])
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 3")
    assert rows(chrome_page) == [["hand-typed", True], ["svc-a", False], ["svc-b", False]]
    assert chrome_page.eval(f"{switch_of('hand-typed')}.disabled")
    chrome_page.eval(f"{switch_of('svc-a')}.click()")
    wait_saved(cid, ["hand-typed", "svc-a"])
    # a name the service does not list is typed into the search and added from there
    search(chrome_page, "hand-new")
    chrome_page.wait_for("document.querySelector('.model-row-add')?.textContent.includes('hand-new')")
    press_enter(chrome_page)
    wait_saved(cid, ["hand-typed", "svc-a", "hand-new"])
    chrome_page.wait_for("document.querySelector('.model-list-tools input').value === ''")
    chrome_page.wait_for(f"{STATUS}.includes('Only the 3 turned on below')")
    assert not chrome_page.eval("[...document.querySelectorAll('.model-list-card button')]"
                                ".some(b => /save/i.test(b.textContent))")
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0


def test_the_chosen_list_follows_the_display_order(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["d-a", "d-b", "d-c"])
    cid = conn.add(client, name="Order", config={"provider": "openai-chat", "auth": "none", "model": "def",
                                                 "api_base": "http://localhost:9000/v1"}, default=True)
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('3 models found')")
    choose_mode(chrome_page, "Only chosen")
    wait_saved(cid, ["def"])
    chrome_page.eval(f"{switch_of('d-c')}.click()")      # turned on in the reverse of their display order
    wait_saved(cid, ["def", "d-c"])
    chrome_page.eval(f"{switch_of('d-a')}.click()")
    wait_saved(cid, ["def", "d-a", "d-c"])
    # a model turned off stays in the list to be turned on again
    chrome_page.eval(f"{switch_of('d-c')}.click()")
    assert rows(chrome_page) == [["def", True], ["d-a", True], ["d-b", False], ["d-c", False]]   # at the click
    wait_saved(cid, ["def", "d-a"])
    # nor does a row move when it is turned on or off
    assert rows(chrome_page) == [["def", True], ["d-a", True], ["d-b", False], ["d-c", False]]


def test_a_switch_answers_the_click_before_the_save_and_goes_back_when_the_save_fails(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["d-a", "d-b"])
    cid = conn.add(client, name="Slow", config={"provider": "openai-chat", "auth": "none", "model": "def",
                                                "api_base": "http://localhost:9000/v1"}, default=True)
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('2 models found')")
    choose_mode(chrome_page, "Only chosen")
    wait_saved(cid, ["def"])
    # the save is held on its way out, as on a slow machine: the switch does not wait for it
    chrome_page.eval("(() => { const real = window.fetch; window.fetch = (url, options) => "
                     "String(url).split('?')[0].endsWith('/api/workbench/connection') "
                     "? new Promise((_, fail) => { window.failSave = () => fail(new TypeError('offline')); }) "
                     ": real(url, options); return true; })()")
    chrome_page.eval(f"{switch_of('d-b')}.click()")
    assert rows(chrome_page) == [["def", True], ["d-a", False], ["d-b", True]]
    # and a save that fails leaves the card showing what the settings file still holds
    chrome_page.eval("window.failSave()")
    chrome_page.wait_for(f"{switch_of('d-b')}.getAttribute('aria-checked') === 'false'")
    assert rows(chrome_page) == [["def", True], ["d-a", False], ["d-b", False]]
    assert session.read_settings()["connections"][cid].get("models") == ["def"]


def test_the_card_names_its_two_states_and_uses_the_apps_own_switches(client, chrome_page):
    cid = conn.add(client, name="Roomy", config={"provider": "openai-chat", "auth": "none", "model": "def",
                                                 "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["def", "saved-a", "saved-b", "saved-c"])
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 4")
    look = chrome_page.eval("""(() => {
      const card = document.querySelector('.model-list-card'), rect = (n) => n.getBoundingClientRect();
      const what = card.querySelector('.what'), status = card.querySelector('.model-list-status');
      const mode = card.querySelector('.model-list-mode'), list = card.querySelector('.model-list');
      return { title: what.textContent.startsWith('Models in the picker'),
        modes: [...mode.querySelectorAll('button')].map((b) => [b.textContent, b.classList.contains('on')]),
        statusWidth: rect(status).width, beside: rect(mode).left >= rect(what).right - 1,
        listBelow: rect(list).top >= rect(what).bottom && rect(list).top >= rect(mode).bottom,
        native: card.querySelectorAll('input[type=checkbox]').length,
        switches: [...card.querySelectorAll('.model-row .switch')].map((b) => b.getAttribute('role')),
        marks: [...card.querySelectorAll('.model-row-mark')].map((m) => m.textContent) };
    })()""")
    assert look["title"] and look["modes"] == [["All from the service", False], ["Only chosen", True]]
    # the title and its explanation used to be squeezed into 92px beside the tools
    assert look["statusWidth"] >= 260 and look["beside"] and look["listBelow"], look
    assert look["native"] == 0 and look["switches"] == ["switch"] * 4, look
    assert look["marks"] == ["in use"], look


def test_a_big_discovery_is_listed_off_until_chosen(client, chrome_page, monkeypatch):
    names = [f"svc-{i:04d}" for i in range(1200)]
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: names)
    cid = conn.add(client, name="Big", config={"provider": "openai-chat", "auth": "none"})
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('1200 models found')")
    # no model in use to start from: nothing is saved, and the card says the picker still follows the service
    choose_mode(chrome_page, "Only chosen")
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 1200")
    assert chrome_page.eval("document.querySelectorAll('.model-row .switch[aria-checked=true]').length") == 0
    chrome_page.wait_for(f"{STATUS}.includes('Until then the picker shows everything')")
    assert "models" not in session.read_settings()["connections"][cid]
    search(chrome_page, "svc-11")
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 100")
    chrome_page.eval(f"{switch_of('svc-1103')}.click()")
    wait_saved(cid, ["svc-1103"])
    assert chrome_page.eval("document.querySelector('.model-list-tools input').value") == "svc-11"


def test_turning_a_model_on_keeps_focus_and_scroll(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [f"svc-{i:02d}" for i in range(30)])
    cid = conn.add(client, name="Scroll", config={"provider": "openai-chat", "auth": "none", "model": "svc-00"},
                   default=True)
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent.includes('30 models found')")
    choose_mode(chrome_page, "Only chosen")
    wait_saved(cid, ["svc-00"])
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 30")
    chrome_page.eval("document.querySelector('.model-list').scrollTop = 120")
    before = chrome_page.eval("document.querySelector('.model-list').scrollTop")
    focused = ("document.activeElement?.getAttribute('role') === 'switch' && "
               "document.activeElement?.closest('.model-row')?.dataset.name === 'svc-05'")
    chrome_page.eval(f"(() => {{ const box = {switch_of('svc-05')}; box.focus({{preventScroll: true}}); "
                     "box.click(); })()")
    wait_saved(cid, ["svc-00", "svc-05"])
    chrome_page.wait_for(f"{STATUS}.includes('Only the 2 turned on below')")
    assert chrome_page.eval(focused)
    assert before > 0 and chrome_page.eval("document.querySelector('.model-list').scrollTop") == before
    # a check that finishes while a switch is focused must not drop the person's place; the re-check is held open
    # so the pending state is observable
    chrome_page.eval("window.finishRecheck = null; (() => { const original = api; api = (path, body) => { "
                     "if (path === '/api/workbench/connection-models') return new Promise((resolve) => { "
                     "window.finishRecheck = () => resolve(original(path, body)); }); "
                     "return original(path, body); }; })()")
    chrome_page.eval("[...document.querySelectorAll('.connection-check button')]"
                     ".find(b => b.textContent === 'Check again').click()")
    chrome_page.wait_for("typeof window.finishRecheck === 'function'")
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('Checking connection')")
    assert chrome_page.eval(focused)
    chrome_page.eval("window.finishRecheck()")
    chrome_page.wait_for("document.querySelector('.connection-check-status')?.textContent"
                         ".includes('30 models found')")
    assert chrome_page.eval(focused)


def test_opening_the_models_card_adds_no_connection_models_request(client, chrome_page):
    cid = conn.add(client, name="Quiet", config={"provider": "openai-chat", "auth": "api_key"})
    save_list(client, cid, ["saved-a", "saved-b"])
    # a ready connection keeps the page on its rows; Quiet stays without a key, so opening its card checks nothing
    conn.add(client, name="Ready", config={"provider": "openai-chat", "auth": "none", "model": "r"}, default=True)
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    chrome_page.eval("window.modelChecks = 0; (() => { const original = api; api = (path, body) => { "
                     "if (path === '/api/workbench/connection-models') { modelChecks++; "
                     "return Promise.reject(new Error('unexpected')); } return original(path, body); }; })()")
    open_connection(chrome_page, cid)
    assert chrome_page.eval("modelChecks") == 0
    # the chosen list renders from the overview alone
    assert rows(chrome_page) == [["saved-a", True], ["saved-b", True]]
    assert chrome_page.eval(f"{STATUS}.includes('Only the 2 turned on below')")


def test_the_conversation_picker_offers_the_saved_list_and_the_edit(client, chrome_page, monkeypatch):
    def unavailable(cfg):
        raise RuntimeError("discovery must not run")
    monkeypatch.setattr(ui, "_fetch_models", unavailable)
    cid = conn.add(client, name="Saved", config={"provider": "openai-chat", "auth": "none", "model": "one",
                                                 "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["one", "two"])
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 2")
    assert chrome_page.eval(ROWS) == ["one", "two"]
    chrome_page.eval("closeMenus()")
    # edit the list in Settings → Models: add a typed name; the picker's next open starts from it
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for("document.querySelectorAll('.model-row[data-name]').length === 2")
    search(chrome_page, "three")
    press_enter(chrome_page)
    wait_saved(cid, ["one", "two", "three"])
    assert session.read_settings()["connections"][cid]["models"] == ["one", "two", "three"]
    chrome_page.eval("document.querySelector('[aria-label=\"Close settings\"]').click()")
    chrome_page.wait_for("!document.querySelector('dialog[open]')")
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 3")
    assert chrome_page.eval(ROWS) == ["one", "two", "three"]
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0


def test_the_new_session_page_offers_the_saved_list(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: pytest.fail("discovery must not run"))
    cid = conn.add(client, name="Saved", config={"provider": "openai-chat", "auth": "none", "model": "one",
                                                 "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["one", "two"])
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    chrome_page.eval("closeMenus(); newConversation()")
    chrome_page.wait_for("!view.session && Boolean(view.overview) && !view.modelsLoading")
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 2")
    assert chrome_page.eval(ROWS) == ["one", "two"]


def test_a_pending_pick_survives_a_list_edit(client, chrome_page, monkeypatch):
    lists = {"now": ["one", "two"]}
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: list(lists["now"]))
    conn.add(client, name="A", config={"provider": "openai-chat", "auth": "none", "model": "one",
                                       "api_base": "http://localhost:9000/v1"}, default=True)
    start(chrome_page, client, wb.create(client))
    chrome_page.wait_for("!view.modelsLoading")
    chrome_page.eval("closeMenus(); newConversation()")
    chrome_page.wait_for("!view.session && Boolean(view.overview) && !view.modelsLoading")
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 2")
    chrome_page.eval("closeMenus(); chooseNext('model', 'two')")
    chrome_page.wait_for("view.next?.model === 'two'")
    # the list is edited (as Settings does) and the overview reloaded: the pick must survive
    cid = session.read_settings()["active_connection"]
    save_list(client, cid, ["one", "two", "six"])
    chrome_page.eval("loadOverview()")
    chrome_page.wait_for("view.overview && !view.modelsLoading")
    assert chrome_page.eval("view.next?.model") == "two"
    assert chrome_page.eval("modelNow()") == "two"
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 3")
    assert chrome_page.eval(ROWS) == ["one", "two", "six"]


def test_all_from_the_service_goes_back_to_discovery_and_remembers_the_choice(client, chrome_page, monkeypatch):
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["live-a", "live-b"])
    cid = conn.add(client, name="Reset", config={"provider": "openai-chat", "auth": "none", "model": "live-a",
                                                 "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["live-a", "saved-x"])
    sid = wb.create(client)
    start(chrome_page, client, sid)
    chrome_page.wait_for("!view.modelsLoading")
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for(f"{STATUS}.includes('Only the 2 turned on below')")
    choose_mode(chrome_page, "All from the service")
    wait_saved(cid, None)
    chrome_page.wait_for(f"{STATUS}.includes('Everything the service offers')")
    assert rows(chrome_page) == []
    # changing one's mind is not a loss: the choice comes back with the mode
    choose_mode(chrome_page, "Only chosen")
    wait_saved(cid, ["live-a", "saved-x"])
    choose_mode(chrome_page, "All from the service")
    wait_saved(cid, None)
    chrome_page.eval("document.querySelector('[aria-label=\"Close settings\"]').click()")
    chrome_page.wait_for("!document.querySelector('dialog[open]')")
    chrome_page.eval("pickModelAndEffort()")
    chrome_page.wait_for("document.querySelectorAll('.pop.models .model-list button').length === 2")
    assert chrome_page.eval(ROWS) == ["live-a", "live-b"]


@pytest.mark.parametrize("failure", [False, True], ids=["saved", "save-failed"])
def test_reopening_during_a_list_save_cannot_reuse_the_previous_reply(client, chrome_page, monkeypatch, failure):
    page = chrome_page
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: ["live-a", "live-b"])
    cid = conn.add(client, name="Slow", config={"provider": "openai-chat", "auth": "none", "model": "live-a",
                                                "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["live-a", "saved-x"])
    start(page, client, wb.create(client))
    page.wait_for("!view.modelsLoading && view.models?.includes('saved-x')")
    # The first picker has its reply, but the browser has not applied it yet. Hold the edit before it reaches disk.
    page.eval("""window.originalApi = api;
        api = async (path, body, signal) => {
          if (body?.operation === 'models') await new Promise((go, fail) => {
            window.saveList = go;
            window.failSave = () => fail(new TypeError('offline'));
          });
          const reply = await originalApi(path, body, signal);
          if (path.endsWith('/models') && !window.finishOld) await new Promise(go => { window.finishOld = go; });
          return reply;
        }; pickModelAndEffort(); window.oldList = view.modelsLoading; void 0""")
    page.wait_for("typeof window.finishOld === 'function'")
    assert page.eval(ROWS) == ["live-a", "saved-x"]
    page.eval("closeMenus()")
    open_models(page)
    open_connection(page, cid)
    choose_mode(page, "All from the service")
    page.wait_for("typeof window.saveList === 'function'")
    page.eval("document.querySelector('[aria-label=\"Close settings\"]').click()")
    page.wait_for("!document.querySelector('dialog[open]')")
    page.eval("pickModelAndEffort()")
    assert page.eval(ROWS) == []
    page.eval("finishOld(); oldList")
    assert page.eval(ROWS) == []
    page.eval("failSave()" if failure else "saveList()")
    wait_saved(cid, ["live-a", "saved-x"] if failure else None)
    page.wait_for("!view.modelsLoading")
    assert page.eval(ROWS) == ["live-a", "saved-x" if failure else "live-b"]


def test_the_models_card_speaks_chinese(client, chrome_page):
    cid = conn.add(client, name="中文", config={"provider": "openai-chat", "auth": "none", "model": "my-model",
                                                "api_base": "http://localhost:9000/v1"}, default=True)
    save_list(client, cid, ["my-model", "extra"])
    start(chrome_page, client, wb.create(client))
    chrome_page.eval("keep('freehand.appearance', {...recall('freehand.appearance',{}), language:'zh'})")
    start(chrome_page, client, wb.create(client))
    open_models(chrome_page)
    open_connection(chrome_page, cid)
    chrome_page.wait_for(f"{STATUS}.includes('只有下面打开的 2 个')")
    assert chrome_page.eval(f"{MODES}.map(b => b.textContent)") == ["服务提供的全部", "只显示选中的"]
    assert chrome_page.eval("Boolean(document.querySelector('[aria-label=\"搜索或添加模型 ID\"]'))")
    assert chrome_page.eval("[...document.querySelectorAll('.model-row-mark')]"
                            ".map(m => m.textContent)") == ["使用中"]
    assert rows(chrome_page) == [["my-model", True], ["extra", True]]
