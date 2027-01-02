"""The composer offers models from its own connection, not another service's history or late discovery."""
from __future__ import annotations

import json

import pytest

from browser_ui import click, key
from fakes import FakeResponses, say
from freehand import session, ui
from freehand.runtime import auth
from repl_driver import wait_until
import test_connections as connections
import test_model_discovery as discovery
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page
model_service = discovery.model_service
CLAUDE = "anthropic/claude-opus-5.5"
DEEPSEEK = ["deepseek-flash", "deepseek-v4-pro"]


def services(client, monkeypatch, provider="anthropic"):
    a = connections.add(client, "A", {"provider": provider, "api_base": "https://a.example/v1",
                                      "model": CLAUDE}, default=True)
    b = connections.add(client, "B", {"provider": "openai-chat", "api_base": "https://b.example/v1",
                                      "model": DEEPSEEK[0], "auth": "none"})
    monkeypatch.setattr(ui, "models_now", lambda cfg: [CLAUDE, "shared"]
                        if cfg["api_base"] == "https://a.example/v1" else [*DEEPSEEK, "shared"])
    return a, b


def activate(client, page, cid):
    assert connections.post(client, operation="activate", id=cid)[0] == 200
    page.eval("loadOverview()")


def picker(page):
    page.eval("closeMenus(); pickModelAndEffort()")
    page.wait_for("!view.modelsLoading")
    return page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)")


def choose(page, model):
    page.eval(f"[...document.querySelectorAll('.model-list button')]"
              f".find(b => b.title === {json.dumps(model)}).click()")
    page.wait_for(f"modelNow() === {json.dumps(model)} && Boolean(document.querySelector('.pop.models'))")


@pytest.mark.parametrize("draft", ["", "Проба 東京 🌿" * 100])
def test_existing_chatgpt_signin_refreshes_composer_before_showing_ready(client, chrome_page, monkeypatch, draft):
    def sign_in():
        monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
        return {"done": True}

    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])
    connections.add(client, "Local", {"provider": "openai-chat", "auth": "none", "model": "local",
                                      "api_base": "http://localhost:9000/v1"})
    connections.add(client, "Work", {"provider": "openai-responses", "auth": "chatgpt", "model": "test"}, default=True)
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval("void newConversation()")
    page.wait_for("!view.session && !view.opening && view.overview?.ready === false")
    monkeypatch.setattr(client.hub, "sign_in", sign_in)
    if draft:
        page.eval("input.focus()")
        page.call("Input.insertText", {"text": draft})
    page.eval("void openSettings('account')")
    button = ".models-simple .conn-sub button.ink"
    page.wait_for(f"Boolean(document.querySelector('{button}'))")
    if draft:
        page.eval(f"document.querySelector('{button}').focus()")
        key(page, "Enter")
    else:
        click(page, button)
    page.wait_for("Boolean(document.querySelector('.models-hero .status.ok'))")
    assert page.eval("view.overview.ready && !view.session")
    assert page.eval("input.value") == draft
    assert not page.exceptions


def test_quota_ring_follows_the_shortest_window_when_periods_swap(client, chrome_page):
    page = chrome_page
    start(page, client, wb.create(client))
    page.wait_for("!serviceLimits.asking")
    rings = page.eval("""(async () => {
      const original = api;
      const windows = [{minutes: 300, used_percent: 91}, {minutes: 10080, used_percent: 13}];
      api = (path, body) => path === '/api/workbench/limits'
        ? {items: [{service: 'plan', state: 'ok', windows}]} : original(path, body);
      const ring = () => $('service').querySelector('.quota-ring');
      await drawService('plan');
      const before = ring()?.style.getPropertyValue('--left');
      [windows[0].minutes, windows[1].minutes] = [10080, 300];
      serviceLimits.at = 0;
      await drawService('plan', true);
      api = original;
      // Read before a session update redraws the button with the real service.
      return [before, ring()?.style.getPropertyValue('--left'), ring()?.classList.contains('low')];
    })()""")
    assert rings == ["9", "87", False]


def test_settings_shows_the_conversations_connection_not_its_endpoint(client, chrome_page, monkeypatch):
    page = chrome_page
    _, b = services(client, monkeypatch)
    monkeypatch.setattr(client.hub, "credentials", lambda: [{"id": "a", "name": "Plan A", "present": True}])
    monkeypatch.setattr("freehand.workbench.limits.read", lambda *args: {
        "service": "a.example", "state": "ok", "windows": [{"minutes": 300, "used_percent": 25}],
    })
    start(page, client, wb.create(client))
    page.wait_for("!!$('service').querySelector('.quota-ring')")
    activate(client, page, b)
    assert page.eval("$('service').textContent") == "A"
    assert "75% left" in page.eval("$('service-card').textContent")
    page.eval("newConversation()")
    page.wait_for("!view.session && Boolean(view.overview)")
    assert page.eval("$('service').textContent") == "B"
    assert "b.example" in page.eval("$('service').title")
    assert page.eval("$('service-card').hidden")


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("provider", ["anthropic", "openai-chat"])
def test_favorites_follow_the_conversations_connection(client, chrome_page, monkeypatch, existing, provider):
    page = chrome_page
    a, b = services(client, monkeypatch, provider)
    sid_a = wb.create(client)
    start(page, client, sid_a)
    assert CLAUDE in picker(page)
    page.eval("document.querySelector('.model-list .star').click()")
    choose(page, CLAUDE)
    activate(client, page, b)
    if existing:
        sid_b = wb.create(client)
        page.eval(f"openSession({json.dumps(sid_b)})")
        activate(client, page, a)  # a default change must not change this session's list or endpoint
    else:
        page.eval("newConversation()")
    page.eval("keep('freehand.recentModels', [...recall('freehand.recentModels', []), 'shared'])")
    assert picker(page) == [*DEEPSEEK, "shared"]
    choose(page, DEEPSEEK[1])
    page.eval("ensureSession()")
    cfg = client.hub.controller(page.eval("view.session")).agent.cfg
    assert cfg["connection_id"] == b and cfg["api_base"] == "https://b.example/v1"
    assert cfg["provider"] == "openai-chat" and cfg["model"] == DEEPSEEK[1]
    assert page.eval("view.state.model_calls") == 0
    page.eval(f"openSession({json.dumps(sid_a)})")
    assert picker(page) == [CLAUDE, "shared"]
    assert page.eval("document.querySelector('.model-heading').textContent") == "Favorites"
    assert page.eval("modelFavorites()") == [CLAUDE]


STAR = ("[...document.querySelectorAll('.model-list button')].find(b => b.title === {name})"
        ".querySelector('.star').click()")
HEADINGS = "[...document.querySelectorAll('.model-list .model-heading')].map(h => h.textContent)"


def test_favorites_are_kept_per_connection(client, chrome_page, monkeypatch):
    # #46: A and B both list "shared"; picking and starring it on A must not make it starred on B
    page = chrome_page
    a, b = services(client, monkeypatch)
    sid_a = wb.create(client)
    start(page, client, sid_a)
    assert page.eval("view.state.connection") == a
    picker(page)
    page.eval(STAR.format(name=json.dumps("shared")))
    choose(page, "shared")
    assert page.eval("modelFavorites()") == ["shared"]
    activate(client, page, b)
    sid_b = wb.create(client)
    page.eval(f"openSession({json.dumps(sid_b)})")
    assert page.eval("view.state.connection") == b
    assert picker(page) == [*DEEPSEEK, "shared"]
    assert page.eval(HEADINGS) == []
    assert page.eval("document.querySelectorAll('.model-list .star.on').length") == 0
    page.eval(STAR.format(name=json.dumps(DEEPSEEK[1])))
    choose(page, DEEPSEEK[1])
    # each connection keeps its own: A's star and pick are still there, B's are B's
    page.eval(f"openSession({json.dumps(sid_a)})")
    assert picker(page) == ["shared", CLAUDE]
    assert page.eval(HEADINGS) == ["Favorites", "All models"]
    assert page.eval(f"modelFavorites({json.dumps(b)})") == [DEEPSEEK[1]]
    # the new-session page uses the default connection's (B's) lists
    page.eval("newConversation()")
    page.wait_for("!view.session && Boolean(view.overview)")
    assert page.eval("view.overview.connection") == b
    assert picker(page) == [DEEPSEEK[1], DEEPSEEK[0], "shared"]
    assert page.eval(HEADINGS) == ["Favorites", "All models"]


def test_lists_kept_before_show_on_each_connection_until_it_has_its_own(client, chrome_page, monkeypatch):
    # one list for every connection, as kept before: nothing starred disappears, and unstarring on one
    # connection leaves the others as they were
    page = chrome_page
    a, b = services(client, monkeypatch)
    sid_a = wb.create(client)
    start(page, client, sid_a)
    page.eval("keep('freehand.favoriteModels', ['shared']); keep('freehand.recentModels', ['shared'])")
    assert picker(page) == ["shared", CLAUDE]
    assert page.eval(HEADINGS) == ["Favorites", "All models"]
    activate(client, page, b)
    sid_b = wb.create(client)
    page.eval(f"openSession({json.dumps(sid_b)})")
    assert picker(page) == ["shared", *DEEPSEEK]
    page.eval(STAR.format(name=json.dumps("shared")))           # unstarred on B only
    assert page.eval("modelFavorites()") == []
    assert page.eval(HEADINGS) == []
    assert picker(page) == [*DEEPSEEK, "shared"]
    page.eval(f"openSession({json.dumps(sid_a)})")
    assert picker(page) == ["shared", CLAUDE]
    assert page.eval(HEADINGS) == ["Favorites", "All models"]
    assert page.eval("recall('freehand.favoriteModels', [])") == ["shared"]     # the old list is left as it was


def test_pending_new_model_does_not_follow_a_default_connection_change(client, chrome_page, monkeypatch):
    page = chrome_page
    a, b = services(client, monkeypatch)
    start(page, client, wb.create(client))
    page.eval("newConversation()")
    picker(page)
    choose(page, CLAUDE)
    page.eval("chooseNext('reasoning_effort', 'high')")
    activate(client, page, b)
    assert page.eval("modelNow()") == DEEPSEEK[0]
    assert page.eval("effortNow()") == "high"
    page.eval("ensureSession()")
    cfg = client.hub.controller(page.eval("view.session")).agent.cfg
    assert cfg["connection_id"] == b and cfg["model"] == DEEPSEEK[0]


@pytest.mark.parametrize("failure", [False, True], ids=["late-list", "late-error"])
def test_old_discovery_cannot_fill_or_finish_a_new_request_even_after_switching_back(
        client, chrome_page, monkeypatch, failure):
    page = chrome_page
    a, b = services(client, monkeypatch)
    sid_a = wb.create(client)
    start(page, client, sid_a)
    picker(page)
    page.eval(f"keep('freehand.recentModels', [{json.dumps(CLAUDE)}]); "
              f"keep('freehand.favoriteModels', [{json.dumps(CLAUDE)}]); "
              "closeMenus(); window.realApi = api; window.modelRequests = []; "
              "api = (url, body) => /\\/models(?:\\?|$)/.test(url) "
              "? new Promise((resolve, reject) => modelRequests.push({url, resolve, reject})) : realApi(url, body); "
              "view.models = null; void prefetchModels(); pickModelAndEffort()")
    assert page.eval("document.querySelectorAll('.model-list button').length") == 0
    activate(client, page, b)
    page.eval("newConversation(); void 0")
    page.wait_for("modelRequests.length === 2")
    assert not page.eval("document.querySelector('.pop.models')")
    page.eval("pickModelAndEffort()")
    assert page.eval("document.querySelectorAll('.model-list button').length") == 0
    page.eval(f"openSession({json.dumps(sid_a)})")
    page.wait_for("modelRequests.length === 3")
    page.eval("pickModelAndEffort()")
    if failure:
        page.eval("modelRequests[0].reject(new Error('old service failed'))")
    else:
        page.eval("modelRequests[0].resolve({models: ['stale-model']})")
    assert page.eval("Boolean(view.modelsLoading)")
    assert page.eval("view.models") is None and page.eval("view.modelsError") is None
    page.eval("modelRequests[1].resolve({models: ['other-service-model']})")
    assert page.eval("Boolean(view.modelsLoading)")
    assert page.eval("document.querySelectorAll('.model-list button').length") == 0
    page.eval(f"modelRequests[2].resolve({{models: [{json.dumps(CLAUDE)}], models_scope: view.state.models_scope}})")
    page.wait_for("!view.modelsLoading")
    assert page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)") == [CLAUDE]
    page.eval("api = realApi")


@pytest.mark.parametrize("discovery", ["listed", "empty", "error"])
def test_unavailable_discovery_keeps_manual_input_without_advertising_global_history(
        client, chrome_page, monkeypatch, discovery):
    page = chrome_page
    a, b = services(client, monkeypatch)
    assert connections.post(client, operation="activate", id=b)[0] == 200

    def unavailable(cfg):
        if discovery == "error":
            raise LookupError("This fixture has no model discovery")
        return DEEPSEEK if discovery == "listed" else []

    monkeypatch.setattr(ui, "models_now", unavailable)
    sid = wb.create(client)
    start(page, client, sid)
    page.eval(f"keep('freehand.recentModels', [{json.dumps(CLAUDE)}]); "
              f"keep('freehand.favoriteModels', [{json.dumps(CLAUDE)}])")
    expected = {"error": [], "empty": [DEEPSEEK[0]], "listed": DEEPSEEK}
    assert picker(page) == expected[discovery]
    page.wait_for("Boolean(document.querySelector('.picker-switch:not([hidden])'))")
    page.eval(f"document.querySelector('.models input').value = {json.dumps(CLAUDE)}; "
              "document.querySelector('.models input').dispatchEvent(new Event('input'))")
    # A search covers the other connections too, so the typed name says which connection would take it.
    assert page.eval("document.querySelector('.model-list button').textContent") == f"Use “{CLAUDE}”B"
    assert page.eval(HEADINGS) == []
    assert page.eval("document.querySelectorAll('.model-list .star').length") == 0
    page.eval("document.querySelector('.models input').value = 'private-model'; "
              "document.querySelector('.models input').dispatchEvent(new Event('input'))")
    choose(page, "private-model")
    cfg = client.hub.controller(sid).agent.cfg
    assert cfg["connection_id"] == b and cfg["api_base"] == "https://b.example/v1"
    assert cfg["model"] == "private-model" and page.eval("view.state.model_calls") == 0


def test_saved_new_model_is_restored_only_for_the_same_connection(client, chrome_page, monkeypatch):
    page = chrome_page
    a, b = services(client, monkeypatch)
    start(page, client, wb.create(client))
    page.eval("newConversation()")
    picker(page)
    choose(page, "shared")
    page.navigate(page.eval("location.href"))
    page.wait_for("Boolean(view.overview) && !view.session")
    assert page.eval("modelNow()") == "shared"
    assert connections.post(client, operation="activate", id=b)[0] == 200
    page.navigate(page.eval("location.href"))
    page.wait_for("Boolean(view.overview) && !view.session")
    assert page.eval("modelNow()") == DEEPSEEK[0]
    # Old versions saved no connection identity; those drafts cannot establish that their model is compatible.
    page.eval(f"view.next = {{model: {json.dumps(CLAUDE)}, reasoning_effort: 'high'}}; keep('next', view.next)")
    page.navigate(page.eval("location.href"))
    page.wait_for("Boolean(view.overview) && !view.session")
    assert page.eval("modelNow()") == DEEPSEEK[0] and page.eval("effortNow()") == "high"


def test_default_change_before_creation_cannot_apply_a_pick_from_the_old_connection(client, chrome_page, monkeypatch):
    page = chrome_page
    a, b = services(client, monkeypatch)
    start(page, client, wb.create(client))
    page.eval("newConversation()")
    picker(page)
    choose(page, CLAUDE)
    assert connections.post(client, operation="activate", id=b)[0] == 200
    page.eval("ensureSession()")  # another window changed the default; this page has not refreshed its overview
    cfg = client.hub.controller(page.eval("view.session")).agent.cfg
    assert cfg["connection_id"] == b and cfg["model"] == DEEPSEEK[0]


@pytest.mark.parametrize("change", ["connection", "model", "during-trust"])
def test_first_message_uses_the_picker_at_send_time(client, chrome_page, monkeypatch, change):
    page = chrome_page
    monkeypatch.setattr(ui, "models_now", lambda cfg: ["shared", "custom-model"])
    first, second = FakeResponses([[say("A")]]), FakeResponses([[say("B")]])
    try:
        config = {"provider": "openai-responses", "model": "shared", "auth": "none"}
        a = connections.add(client, "Desk A", dict(config, api_base=first.url), default=True)
        b = connections.add(client, "Desk B", dict(config, api_base=second.url))
        start(page, client, wb.create(client))
        page.eval(f"openFolder({json.dumps(str(client.hub.cwd))})" if change == "during-trust" else "newConversation()")
        page.eval("setInput('local test message')")
        if change == "during-trust":
            picker(page)
            choose(page, "custom-model")
            page.eval("closeMenus()")
            session.save_setting("projects", {})
            page.eval("window.sending = send(); void 0")
            page.wait_for("!!document.querySelector('.trust-folder')")
            activate(client, page, b)  # the overview refresh clears the pending model before the retry
            page.eval("document.querySelector('.choices button:last-child').click(); sending")
        else:
            # A second window changes the default before this window's next overview refresh.
            if change == "model":
                session.save_setting("model", "new-default")
            else:
                assert connections.post(client, operation="activate", id=b)[0] == 200
            assert "Desk A" in page.eval("$('model').textContent")
            assert page.eval("modelNow()") == "shared"
            page.eval("send()")
        wait_until(lambda: first.requests or second.requests)
        assert len(first.requests) == 1 and not second.requests
        assert first.requests[0]["model"] == ("custom-model" if change == "during-trust" else "shared")
        assert "local test message" in json.dumps(first.requests[0]["input"])
        assert page.eval("view.state.connection") == a
        saved = session.read_settings()
        assert saved["active_connection"] == (a if change == "model" else b)
        assert saved["model"] == ("new-default" if change == "model" else "shared")
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("deleted", [True, False])
def test_first_send_keeps_draft_if_connection_is_deleted_or_edited(client, chrome_page, monkeypatch, deleted):
    page = chrome_page
    a, b = services(client, monkeypatch)
    assert connections.post(client, operation="activate", id=b)[0] == 200
    start(page, client, wb.create(client))
    page.eval("newConversation()")
    page.eval("window.realApi = api; window.sent = false; api = (path, body) => {"
              "if (path.endsWith('/message')) { sent = true; return Promise.resolve({}); }"
              "return realApi(path, body); }")
    if deleted:
        assert connections.post(client, operation="activate", id=a)[0] == 200
        assert connections.post(client, operation="delete", id=b, confirm=True)[0] == 200
    else:
        cfg = {"provider": "openai-chat", "api_base": "https://edited.example/v1", "model": DEEPSEEK[0], "auth": "none"}
        assert connections.post(client, id=b, name="Edited B", config=cfg)[0] == 200
    assert page.eval("pickerConnection()") == b
    page.eval("setInput('Keep this draft'); send()")
    assert not page.eval("sent")
    assert page.eval("!view.session && input.value === 'Keep this draft' && !!$('notice').textContent")


def test_editing_a_connection_invalidates_its_cache_but_preserves_the_old_session(client, chrome_page, monkeypatch):
    page = chrome_page
    a, b = services(client, monkeypatch)
    assert connections.post(client, operation="activate", id=b)[0] == 200
    sid = wb.create(client)
    before = client.hub.controller(sid).agent.cfg.copy()
    start(page, client, sid)
    page.eval("newConversation()")
    assert picker(page) == [*DEEPSEEK, "shared"]
    choose(page, DEEPSEEK[1])
    scope = page.eval("view.overview.models_scope")
    assert connections.post(client, id=b, name="Edited B", config={"provider": "openai-chat", "auth": "none",
                            "api_base": "https://edited.example/v1", "model": "new-model"})[0] == 200
    monkeypatch.setattr(ui, "models_now", lambda cfg: ["new-model"]
                        if cfg["api_base"] == "https://edited.example/v1" else DEEPSEEK)
    page.eval("loadOverview()")
    assert page.eval("view.overview.models_scope") != scope
    assert page.eval("modelNow()") == "new-model" and picker(page) == ["new-model"]
    page.eval(f"openSession({json.dumps(sid)})")
    assert set(picker(page)) == set(DEEPSEEK)
    assert client.hub.controller(sid).agent.cfg == before


def test_model_scope_is_shared_by_state_and_discovery_and_ignores_model_and_effort(client, monkeypatch):
    a, b = services(client, monkeypatch)
    sid = wb.create(client)
    scope = client.request("/api/state")[1]["models_scope"]
    assert scope == client.request("/api/models")[1]["models_scope"]
    assert scope == client.request(f"/api/sessions/{sid}")[1]["state"]["models_scope"]
    assert scope == client.request(f"/api/sessions/{sid}/models")[1]["models_scope"]
    client.hub.controller(sid).configure("model", "shared")
    client.hub.controller(sid).configure("reasoning_effort", "high")
    assert client.hub.controller(sid).state()["models_scope"] == scope
    assert connections.post(client, operation="activate", id=b)[0] == 200
    assert client.request("/api/state")[1]["models_scope"] != scope
    assert client.request(f"/api/sessions/{sid}/models")[1]["models_scope"] == scope


def test_discovery_from_a_new_default_cannot_be_shown_under_the_old_scope(client, chrome_page, monkeypatch):
    page = chrome_page
    a, b = services(client, monkeypatch)
    start(page, client, wb.create(client))
    page.eval("newConversation()")
    assert picker(page) == [CLAUDE, "shared"]
    page.eval("closeMenus()")
    assert connections.post(client, operation="activate", id=b)[0] == 200
    page.eval("pickModelAndEffort()")
    page.wait_for(f"view.overview.model === {json.dumps(DEEPSEEK[0])} && !view.modelsLoading")
    assert not page.eval("document.querySelector('.pop.models')")
    assert picker(page) == [*DEEPSEEK, "shared"]


@pytest.mark.parametrize("change", [
    {"connection_id": "other"}, {"provider": "anthropic"}, {"api_base": "https://other.example/v1"},
    {"api_key_env": "OTHER_KEY"}, {"auth": "api_key"}, {"gateway": {"api_base": "https://gateway.example/v1"}},
])
def test_model_scope_changes_with_connection_identity(change):
    cfg = {"connection_id": "one", "provider": "openai-chat", "api_base": "https://one.example/v1",
           "api_key_env": "ONE_KEY", "auth": "none"}
    scope = ui.models_scope(cfg)
    assert len(scope) == 64 and set(scope) <= set("0123456789abcdef")
    assert ui.models_scope({**cfg, **change}) != scope
    assert ui.models_scope({**cfg, "model": "custom", "reasoning_effort": "high"}) == scope


def test_gateway_model_scope_does_not_change_with_the_models_route():
    gateway = {"api_base": "https://gateway.example/v1", "anthropic_api_base": "https://claude.example"}
    cfg = {"connection_id": "gateway", "gateway": gateway, "provider": "openai-chat"}
    assert ui.models_scope(cfg) == ui.models_scope({**cfg, "provider": "anthropic",
                                                  "api_base": "https://claude.example", "model": CLAUDE})


@pytest.mark.parametrize("existing", [False, True], ids=["new", "existing"])
@pytest.mark.parametrize("failure,detail", [(401, "Authentication failed (HTTP 401)"),
                                          (404, "a model ID can still be entered manually"),
                                          ("timeout", "Connection check timed out")])
def test_safe_discovery_errors_keep_manual_model_entry(
        client, chrome_page, model_service, monkeypatch, existing, failure, detail):
    page = chrome_page
    discovery.configure(client, model_service)
    if failure == "timeout":
        def timeout(cfg):
            raise TimeoutError(discovery.PRIVATE)
        monkeypatch.setattr(ui, "models_now", timeout)
    else:
        model_service.status = failure
    start(page, client, wb.create(client))
    if not existing:
        page.eval("newConversation()")
    assert picker(page) == []
    assert detail in page.eval("document.querySelector('.model-list .empty').textContent")
    assert discovery.PRIVATE not in page.eval("document.body.textContent")
    page.eval("document.querySelector('.models input').value = 'private-model'; "
              "document.querySelector('.models input').dispatchEvent(new Event('input'))")
    choose(page, "private-model")
    page.eval("ensureSession()")
    assert client.hub.controller(page.eval("view.session")).agent.cfg["model"] == "private-model"
    assert page.eval("view.state.model_calls") == 0
    assert not page.exceptions


def test_persistent_is_an_explicit_choice_only_on_the_supported_model(client, chrome_page, monkeypatch):
    from browser_ui import click, review_screenshots
    from freehand import session

    model = "gpt-6.3-astra"
    session.save_setting("model", model)
    session.save_setting("auth", "api_key")
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [model, "gpt-6.2-astra", "gpt-6.2-sol"])
    page = chrome_page
    sid = wb.create(client)
    start(page, client, sid)
    assert model in picker(page)
    assert page.eval("effortNow()") == "high"
    assert page.eval("document.querySelector('.efforts .seg button:last-child').textContent") == "Persistent"
    click(page, ".efforts .seg button:last-child")
    page.wait_for("effortNow() === 'persistent'")
    picker(page)
    page.wait_for("document.querySelector('.efforts .on')?.textContent === 'Persistent'")
    assert "24 hours" in page.eval("document.querySelector('.efforts').textContent")
    assert page.eval("new Set([...document.querySelectorAll('.efforts button')].map(b => b.offsetTop)).size") == 1
    review_screenshots(page, "native-persistent")
    choose(page, "gpt-6.2-astra")
    page.wait_for("!document.querySelector('.efforts').textContent.includes('Persistent')")
    assert page.eval("effortNow()") == "high"
    assert client.hub.controller(sid).agent.meta["model_calls"] == 0
