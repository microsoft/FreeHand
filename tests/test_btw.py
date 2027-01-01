"""Side questions never enter the main agent loop."""
import json
import re
import threading

import pytest

import browser_ui
import test_next_question as next_question
import test_web_timeline as timeline
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, say
from freehand import btw, session, tui, ui
from freehand.runtime import providers
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until

client = next_question.client
page = timeline.page


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_tool_free_side_answer(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(Agent, "credentials", lambda self: ("test-key", "api_key"))
    reply = "A separate answer.\nWith a second line."
    factory, script = {"openai-responses": (FakeResponses, [[say(reply)]]),
                       "openai-chat": (FakeChat, [{"content": reply}]),
                       "anthropic": (FakeAnthropic, [[text(reply)]])}[provider]
    srv = factory(script)
    try:
        cfg = {"provider": provider, "api_base": srv.url,
               "request_extra": {"tools": [{"name": "unwanted"}], "provider": {"data_collection": "deny"}},
               "model": "claude-opus-5-5" if provider == "anthropic" else "fake"}
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(cfg)
        parent.provider = providers.get(provider)
        parent.prompt = "The original system prompt"
        parent.items = [parent.provider.user([{"type": "input_text", "text": f"Message {i}"}]) for i in range(12)]
        parent.request_ends = [5]
        question = btw.Question(parent, "How?")
        parent.items[0].clear()  # a concurrent edit cannot change the snapshot
        chunks = []
        assert question.answer(chunks.append) == reply
        assert "".join(chunks) == reply and len(srv.requests) == 1
        wire = srv.requests[0]
        assert wire["tools"] and "unwanted" not in json.dumps(wire)
        # a changed tool_choice would make Anthropic bill the cached conversation again
        assert wire.get("tool_choice") == (None if provider == "anthropic" else "none")
        assert wire.get("provider") == ({"data_collection": "deny"} if provider == "openai-chat" else None)
        assert all(t in json.dumps(wire) for t in (parent.prompt, "Message 0", "Message 11", "How?"))
        if provider == "anthropic":
            assert "cache_control" in json.dumps(wire["messages"][4])
            assert parent.request_ends == [5]
    finally:
        srv.close()


def test_no_side_tools_or_agent_backends(tmp_path):
    marker = tmp_path / "should-not-run"
    srv = FakeResponses([[call("bash", 1, command=f"touch {marker}")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_base=srv.url, auth="none")
        asked = btw.Question(parent, "Run this")
        assert asked.answer() == "" and asked.note == btw.TOOL_CALL
        parent.cfg["provider"] = "copilot"
        asked = btw.Question(parent, "Run this")
        assert asked.answer() == "" and asked.note == btw.UNSUPPORTED
        assert not marker.exists() and len(srv.requests) == 1
    finally:
        srv.close()


def test_busy_web_session_stays_unchanged(client, tmp_path):
    srv = FakeResponses([[say("Main answer")], [say("Side answer")]])
    try:
        session.save_setting("api_base", srv.url)
        sid, c = next_question.create(client, tmp_path)
        c.send("Main question")
        wait_until(lambda: not c.busy)
        c.agent.journal("reasoning", text="hidden thought")
        files = [c.dir / name for name in ("transcript.json", ".state/meta.json", "log/journal.jsonl")]
        before = [p.read_bytes() for p in files]
        path = f"/api/sessions/{sid}/btw"
        c.busy = True
        try:
            assert client.request(path, {"id": "one", "text": "  "})[0] == 400
            assert client.request(path, {"id": "two", "text": "Why?"}) == (200, {"text": "Side answer", "note": ""})
            assert c.busy and not c.side
            first, second = srv.requests
            for field in ("model", "tools", "instructions", "prompt_cache_key", "reasoning"):
                assert first[field] == second[field]
            assert second["input"][:len(first["input"])] == first["input"]
            headers = [{k.lower(): v for k, v in h.items()} for h in srv.headers]
            assert headers[0]["session_id"] == headers[1]["session_id"]
            wire = json.dumps(second)
            assert "Main question" in wire and "Main answer" in wire and "hidden thought" not in wire
            assert [p.read_bytes() for p in files] == before
        finally:
            c.busy = False
    finally:
        srv.close()


def on_screen():
    """The side question's own window, which never reaches the scrollback."""
    screen = tui._questions[-1].renderer.last_rendered_screen if tui._questions else None
    return "\n".join("".join(row[x].char for x in sorted(row)) for _, row in sorted(screen.data_buffer.items())) \
        if screen else ""


def test_terminal_btw_during_turn(tmp_path, monkeypatch):
    copied = []
    monkeypatch.setattr(tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    release = threading.Event()
    drawn = threading.Event()
    original = ui.Md.__init__

    def render(self, answer, *args, **kwargs):
        original(self, answer, *args, **kwargs)
        if answer == "Side answer":
            drawn.set()

    monkeypatch.setattr(ui.Md, "__init__", render)

    def main(body):
        release.wait(15)
        return [say("Main answer")]

    srv = FakeResponses([main, [say("Side answer")], [say("Next answer")]])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.send("Main task\r")
        wait_until(lambda: srv.requests)
        drv.send("/btw Why?\r")
        wait_until(lambda: drv.app.asking == "Side question", timeout=8)
        assert drawn.wait(5)
        wait_until(lambda: "c to copy" in on_screen(), timeout=5, what="the finished answer")
        assert re.search(r"● .+…  \d+s", on_screen())                                 # the main turn, still at work
        drv.send("c")
        wait_until(lambda: "copied" in on_screen(), timeout=5)
        assert copied == ["Side answer"]
        assert drv.app.busy and drv.app.turns_started == 1
        assert "Why?" not in drv.out and "Why?" not in str(drv.app.prompt.buffer.history.get_strings())
        drv.send("\x1b")
        wait_until(lambda: drv.app.asking is None)
        release.set()
        drv.wait_idle()
        drv.turn("Next task")
        assert len(srv.requests) == 3 and "Why?" in json.dumps(srv.requests[1])
        assert "Side answer" not in json.dumps(srv.requests[2]) and "Why?" not in json.dumps(srv.requests[2])
    finally:
        release.set()
        drv.quit()
        srv.close()


def fake_side(page, reply):
    """An open conversation at work, whose side questions the page's own script answers."""
    page.eval("view.session = 'example'; setState({id:'example', model:'fake', project:null, busy:true}); "
              "window.sideCalls = []; window.baseApi = api; api = async (path, body, signal, onDelta) => { "
              "if (!path.startsWith('/api/sessions/example/')) return baseApi(path, body); "
              f"sideCalls.push({{path,body}}); {reply} }}; freehandLanguage('en'); $('input').focus()")


def test_browser_side_panel_during_turn(page):
    fake_side(page, "return {text:`Side answer ${sideCalls.length} <b>literal</b>`, note:''};")
    page.call("Input.insertText", {"text": "/btw Why?"})
    browser_ui.key(page, "Enter")
    page.wait_for("view.drawer === 'side' && $('drawer').textContent.includes('Side answer 1 <b>literal</b>')")
    assert page.eval("!$('dialog').open && !$('input').value && sideCalls[0].path === '/api/sessions/example/btw' "
                     "&& sideCalls[0].body.text === 'Why?' && !sideCalls[0].body.earlier.length")
    # a follow-up is asked in the panel, and what was asked there before goes along
    page.wait_for("document.activeElement === document.querySelector('.side-ask textarea')")
    page.call("Input.insertText", {"text": "And then?"})
    browser_ui.key(page, "Enter")
    page.wait_for("$('drawer').textContent.includes('Side answer 2')")
    assert page.eval("sideCalls[1].body.earlier") == [{"question": "Why?", "answer": "Side answer 1 <b>literal</b>"}]
    assert page.eval("view.state.busy && !$('log').textContent.includes('Side answer') "
                     "&& !sentElsewhere().includes('/btw Why?')")
    # closed or behind another tab, the thread is kept
    browser_ui.key(page, "Escape")
    page.wait_for("$('drawer').hidden")
    page.eval("openSide()")
    page.wait_for("document.querySelectorAll('.side-exchange').length === 2")
    assert page.eval("document.querySelector('.drawer-tabs .on').dataset.panel") == "side"
    assert page.eval("document.querySelectorAll('.drawer-tabs button').length") == 5
    assert "not saved" in page.eval("document.querySelector('.side-kept').textContent")


def test_browser_side_question_can_be_stopped(page):
    fake_side(page, "return body.cancel ? {} : new Promise(() => {});")
    page.eval("openSide('Waiting')")
    page.wait_for("sideCalls.length === 1 && document.querySelector('.side-ask button').title === 'Stop'")
    browser_ui.click(page, ".side-ask button")
    page.wait_for("sideCalls.length === 2")
    assert page.eval("view.state.busy && sideCalls[1].body.cancel && sideCalls[1].body.id === sideCalls[0].body.id")


def test_cancel_only_the_matching_side_request(client, tmp_path, monkeypatch):
    sid, c = next_question.create(client, tmp_path)
    path = f"/api/sessions/{sid}/btw"
    started = threading.Event()

    def respond(agent, token, kind):
        started.set()
        agent._cancel.wait(5)
        agent._check_cancel()
        raise AssertionError("missing cancellation")

    monkeypatch.setattr(Agent, "_send_once", respond)
    worker = threading.Thread(target=client.request, args=(path, {"id": "one", "text": "Why?"}))
    worker.start()
    try:
        assert started.wait(5)
        assert client.request(path, {"id": "two", "text": "Another?"})[0] == 409
        assert client.request(path, {"id": "two", "cancel": True})[0] == 200
        assert c.side and not c.side[1].stopped.is_set()
        assert client.request(path, {"id": "one", "cancel": True})[0] == 200
        worker.join(2)
        assert not worker.is_alive() and not c.side and not c.agent._cancel.is_set()
    finally:
        c.cancel_side()
        worker.join(5)


def test_browser_btw_real_session_preserves_original_text(page, tmp_path):
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("A lock protects the queue.")], [say("Continue")], [say("Follow-up")]])
    session.save_setting("api_base", srv.url)
    try:
        sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
        page.eval("api(at('message'), {text:'Explain the lock'}).then(() => true)")
        page.wait_for("!view.state.busy && $('log').textContent.includes('protects the queue')")
        page.eval("freehandLanguage('en'); $('input').focus()")
        page.call("Input.insertText", {"text": "/btw"})
        page.wait_for("!$('popup').hidden")
        browser_ui.key(page, "Tab")
        page.wait_for("$('input').value === '/btw '")
        page.call("Input.insertText", {"text": "Next"})
        browser_ui.key(page, "Enter")
        page.wait_for("$('drawer').textContent.includes('Continue')")
        page.eval("freehandLanguage('zh-TW')")
        page.wait_for("document.documentElement.lang === 'zh-TW' "
                      "&& document.querySelector('.side-kept').textContent.startsWith('臨時對話')")
        assert page.eval("document.querySelector('.side-asked').textContent") == "Next"
        assert page.eval("document.querySelector('.side-answer').textContent") == "Continue"
        browser_ui.review_screenshots(page, "btw")
        page.eval("freehandLanguage('en'); askSide(sideThread(), 'And now?')")
        page.wait_for("$('drawer').textContent.includes('Follow-up')")
        assert len(srv.requests) == 3 and "A lock protects the queue." in json.dumps(srv.requests[1])
        last = json.dumps(srv.requests[2]["input"][-1])
        assert all(part in last for part in ("Question: Next", "Answer: Continue", "And now?"))
    finally:
        srv.close()


def test_pending_tool_is_paired_only_in_snapshot(tmp_path):
    srv = FakeResponses([[say("It's still running.")]])
    try:
        agent = Agent(tmp_path / "parent")
        agent.cfg.update(api_base=srv.url, auth="none", prompt_cache_key=False)
        agent.items = [call("bash", 1, command="echo hello"), agent.provider.tool_result("call_bash_1", "prior result"),
                       call("bash", 2, command="unfinished")]
        before = json.dumps(agent.items)
        assert btw.Question(agent, "Done?").answer() == "It's still running."
        wire = srv.requests[0]
        assert "prompt_cache_key" not in wire and "session_id" not in {k.lower() for k in srv.headers[0]}
        assert "prior result" in json.dumps(wire["input"])
        assert len(wire["input"]) == 5
        assert "still pending" in wire["input"][-2]["output"]
        assert json.dumps(agent.items) == before
    finally:
        srv.close()


def test_browser_renders_stream_before_completion(page, tmp_path, monkeypatch):
    release = threading.Event()

    def respond(agent, token, kind):
        agent._on_stream("response.reasoning_summary_text.delta", {"delta": "hidden"})
        agent._on_stream("response.output_text.delta", {"delta": "**片段**"})
        release.wait(8)
        return {"status": "completed", "output": [say("**片段** and `done`")]}

    monkeypatch.setattr(Agent, "_send_once", respond)
    session.set_trust(tmp_path, True)
    try:
        sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
        page.eval("setInput('/btw Preview'); grow(); void send()")
        page.wait_for("document.querySelector('.side-answer strong')?.textContent === '片段'", timeout=5)
        assert not page.eval("$('drawer').textContent.includes('hidden') || $('log').textContent.includes('片段')")
        release.set()
        page.wait_for("document.querySelector('.side-answer code')?.textContent === 'done'")
        browser_ui.key(page, "Escape")
    finally:
        release.set()


def parent_of(tmp_path, srv, provider="openai-responses", **cfg):
    agent = Agent(tmp_path / "parent")
    agent.cfg.update(provider=provider, api_base=srv.url, model="fake", auth="none", **cfg)
    agent.provider = providers.get(provider)
    agent.items = [agent.provider.user([{"type": "input_text", "text": "Hello"}])]
    return agent


@pytest.mark.parametrize("model,choice", [("anthropic/claude-fable-5-2", None), ("gpt-6.1-sol", "none")])
def test_claude_behind_a_gateway_keeps_its_cached_conversation(tmp_path, model, choice):
    srv = FakeChat([{"content": "Yes."}])
    try:
        parent = parent_of(tmp_path, srv, "openai-chat")
        parent.cfg["model"] = model
        assert btw.Question(parent, "Sure?").answer() == "Yes."
        assert srv.requests[0].get("tool_choice") == choice
    finally:
        srv.close()


@pytest.mark.parametrize("provider", ["anthropic", "openai-chat"])
def test_claude_is_asked_again_without_tools_if_it_calls_one(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(Agent, "credentials", lambda self: ("test-key", "api_key"))
    marker = tmp_path / "should-not-run"
    command = {"command": f"touch {marker}"}
    if provider == "anthropic":
        use = {"type": "tool_use", "id": "t1", "name": "bash", "input": command}
        srv = FakeAnthropic([[text("Let me check."), use], [text("It is a lock.")]])
    else:
        srv = FakeChat([{"content": "Let me check.", "tool_calls": [("bash", command)]}, {"content": "It is a lock."}])
    try:
        parent = parent_of(tmp_path, srv, provider)
        parent.cfg["model"] = "claude-opus-5-5"
        asked = btw.Question(parent, "Why?")
        assert asked.answer() == "It is a lock." and not asked.note
        first, second = srv.requests
        assert "tool_choice" not in first and "Let me check." not in json.dumps(second)
        assert len(second["messages"]) == len(first["messages"]) and "Why?" in json.dumps(second["messages"][-1])
        assert second["tool_choice"] == ({"type": "none"} if provider == "anthropic" else "none")
        assert not marker.exists()
    finally:
        srv.close()


def test_the_work_done_so_far_in_this_turn_is_included(tmp_path):
    """Asked mid-turn: the steps that finished are there, and the reply still being written is not."""
    writing, release = threading.Event(), threading.Event()

    def second(body):
        writing.set()
        release.wait(15)
        return [say("All done")]

    first = [say("Step one"), call("bash", 1, command="echo half-way-result")]
    srv = FakeResponses([first, second, [say("Side answer")]])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.send("Do the long task\r")
        assert writing.wait(10)
        assert btw.Question(drv.app.agent, "What did you find?").answer() == "Side answer"
        wire = json.dumps(srv.requests[2]["input"])
        assert all(part in wire for part in ("Do the long task", "Step one", "half-way-result", "What did you find?"))
        assert "All done" not in wire
    finally:
        release.set()
        drv.wait_idle()
        drv.quit()
        srv.close()


@pytest.mark.parametrize("end", ["timeout", "cut off", "disconnected"])
def test_text_that_arrived_survives_an_early_end(tmp_path, monkeypatch, end):
    def respond(agent, token, kind):
        agent._on_stream("response.output_text.delta", {"delta": "The first half"})
        if end == "timeout":
            agent._cancel.wait(5)
            agent._check_cancel()
        if end == "disconnected":
            raise providers.StreamInterrupted("gone")
        return {"status": "incomplete", "output": [say("The first half")]}

    monkeypatch.setattr(Agent, "_send_once", respond)
    monkeypatch.setattr(btw, "TIMEOUT", 0.2 if end == "timeout" else 30)
    srv = FakeResponses([])
    try:
        asked = btw.Question(parent_of(tmp_path, srv), "Why?")
        assert asked.answer() == "The first half"
        assert asked.note == (btw.TIMED_OUT if end == "timeout" else btw.CUT_OFF)
    finally:
        srv.close()


@pytest.mark.parametrize("status,body,words", [
    (401, "bad key", "HTTP 401"), (429, "slow down", "limiting requests"), (400, "prompt is too long", "too long")])
def test_a_failure_says_why(tmp_path, monkeypatch, status, body, words):
    def respond(agent, token, kind):
        raise providers.HTTPStatusError(status, json.dumps({"error": {"message": body}}))

    monkeypatch.setattr(Agent, "_send_once", respond)
    srv = FakeResponses([])
    try:
        asked = btw.Question(parent_of(tmp_path, srv), "Why?")
        assert asked.answer() == "" and words in asked.note
    finally:
        srv.close()


def test_browser_keeps_partial_text_and_says_why(page):
    fake_side(page, "onDelta('Half an '); return {text:'Half an answer', "
                    "note:'The answer was cut off before it finished.'};")
    page.eval("setInput('/btw Why?'); grow(); void send()")
    page.wait_for("$('drawer').textContent.includes('cut off before it finished')")
    assert "Half an answer" in page.eval("$('drawer').textContent")
    browser_ui.review_screenshots(page, "btw-cut-off")
    page.eval("freehandLanguage('zh')")
    page.wait_for("$('drawer').textContent.includes('回答尚未完成就被截断')")
