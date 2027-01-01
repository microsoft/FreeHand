"""Retry presentation in Chromium, including closed blocks, reconnects and untrusted diagnostics."""
from __future__ import annotations

import json

from freehand import control, session
import test_web_timeline as timeline

page = timeline.page


def begin(page):
    page.eval("drawHistory([]); view.state = {busy:true}; "
              "show({type:'user',n:0,text:'Check this'}); show({type:'model_call',turn:1})")


def show(page, event):
    page.eval(f"show({json.dumps(event)})")


def test_manual_retry_revives_only_the_last_fold_and_tracks_new_output(page):
    history = [
        {"type": "user", "n": 0, "at": 100, "text": "Check this"},
        {"type": "tool", "name": "bash", "args": {"command": "echo first"}, "ok": True, "output": "first"},
        {"type": "user", "queued": True, "at": 110, "text": "Also check the build"},
        {"type": "tool", "name": "bash", "args": {"command": "echo build"}, "ok": True, "output": "build"},
        {"type": "turn_end", "status": "error", "turn": 0, "at": 140, "summary": "Connection lost"},
    ]
    page.eval(f"drawHistory({json.dumps(history)})")
    show(page, {"type": "hello", "state": {"busy": False, "project": None, "cwd": "/work", "queued": []}})
    assert "Worked for 30s" in page.eval("log.innerText")
    show(page, {"type": "turn_resume"})
    show(page, {"type": "model_call", "turn": 2})
    assert page.eval("[...log.querySelectorAll('.turn > summary > span:first-child')].map(n => n.textContent)") == [
        "Worked for 10s", "Retrying…"]
    assert not page.eval("Boolean(log.querySelector('.receipt.err'))")
    assert page.eval("Boolean(view.turnStart && log.querySelector('.turn.live .took').textContent)")
    page.eval("view.turnStart = Date.now() - 5000; tick()")
    assert page.eval("log.querySelector('.turn.live .took').textContent") == "5s"
    clock = page.eval("view.turnStart")
    line = "log.querySelector('.turn.live .shimmer').textContent"
    show(page, {"type": "retry_end"})
    assert page.eval(line) == "Thinking"
    show(page, {"type": "text", "delta": "Build passed", "buffered": True})
    assert page.eval(line) == "Writing"
    assert page.eval("view.turnStart") == clock
    show(page, {"type": "turn_end", "status": "done", "at": 145})
    assert not page.eval("Boolean(log.querySelector('.turn.live'))")
    assert page.eval("log.querySelectorAll('.turn [data-kind=tool]').length") == 2
    assert page.eval("log.querySelector('.say.final').innerText.includes('Build passed')")


def test_manual_retry_survives_reload_and_can_fail_again_or_stop(page):
    history = [{"type": "user", "n": 0, "text": "Check this"},
               {"type": "tool", "name": "bash", "args": {"command": "echo ok"}, "ok": True, "output": "ok"},
               {"type": "turn_end", "status": "error", "turn": 0, "summary": "Connection lost"},
               {"type": "turn_resume"}]
    page.eval(f"drawHistory({json.dumps(history)}, true); freehandLanguage('zh')")
    show(page, {"type": "hello", "state": {"busy": True, "project": None, "cwd": "/work", "queued": []}})
    assert page.eval("log.querySelectorAll('.turn.live').length") == 1
    page.wait_for("log.querySelector('.turn.live .shimmer').textContent === '正在重试…'")
    # The journal still ends at turn_resume when a response has begun but no text has arrived.
    state = {"busy": True, "resuming": False, "project": None, "cwd": "/work", "queued": []}
    page.eval(f"drawOpening({json.dumps({'history': history, 'state': state})})")
    page.wait_for("log.querySelector('.turn.live .shimmer').textContent === '思考中'")
    show(page, history[2])
    assert page.eval("log.querySelectorAll('.receipt.err .again').length") == 1
    assert not page.eval("Boolean(log.querySelector('.turn.live'))")
    show(page, history[3])
    show(page, {"type": "stopping"})
    assert page.eval("log.querySelector('.turn.live .shimmer').dataset.label") == "Stopping…"
    show(page, {"type": "turn_end", "status": "interrupted"})
    assert not page.eval("Boolean(log.querySelector('.turn.live, .receipt.err'))")


def test_manual_retry_button_shows_pending_request_and_recovers_on_rejection(page):
    timeline.draw(page, [{"type": "user", "n": 0, "text": "Check this"},
                         {"type": "turn_end", "status": "error", "turn": 0, "summary": "Connection lost"}])
    page.eval("api = () => new Promise((_, reject) => window.rejectResume = reject); "
              "log.querySelector('.again').click()")
    assert page.eval("log.querySelector('.again:disabled').textContent") == "Retrying…"
    page.eval("window.rejectResume(new Error('Offline'))")
    page.wait_for("log.querySelector('.again:enabled')?.textContent === 'Try again'")


def test_retry_removes_all_failed_blocks_and_preserves_completed_tools(page):
    begin(page)
    show(page, {"type": "tool_start", "name": "bash", "args": {"command": "echo checked"}})
    show(page, {"type": "tool_end", "name": "bash", "ok": True, "output": "checked", "status": "exit 0"})
    show(page, {"type": "model_call", "turn": 2})
    for event in [
        {"type": "reasoning", "delta": "Failed thought"}, {"type": "block_end"},
        {"type": "text", "delta": "Failed first paragraph"}, {"type": "block_end"},
        {"type": "text", "delta": "Failed second paragraph"},
    ]:
        show(page, event)
    show(page, {"type": "retry", "reason": "stream cut", "detail": "Unexpected end of stream",
                "layer": "stream", "attempt": 1, "max_retries": 5, "wait_s": 10})
    page.wait_for("Boolean(log.querySelector('.retry-status'))")
    assert page.eval("log.querySelector('.turn.live .shimmer').textContent") == "Retrying…"
    assert "Failed" not in page.eval("log.textContent")
    assert page.eval("log.querySelectorAll('[data-kind=tool]').length") == 1
    assert "1/5" in page.eval("log.querySelector('.retry-status').textContent")
    show(page, {"type": "text", "delta": "Recovered answer"})
    assert not page.eval("Boolean(log.querySelector('.retry-status'))")
    assert page.eval("log.querySelectorAll('.say:not(.think)').length") == 1


def test_diagnostics_are_visible_escaped_and_countdown_does_not_duplicate(page):
    begin(page)
    detail = '<img src=x onerror="window.attacked=true"> upstream busy'
    show(page, {"type": "retry", "status": 503, "reason": "HTTP 503", "detail": detail,
                "layer": "request", "attempt": 2, "max_retries": 4, "wait_s": 10})
    page.eval("drawRetry(); foldLive(); drawRetry()")
    assert page.eval("log.querySelectorAll('.retry-status').length") == 1
    assert detail in page.eval("log.querySelector('.diagnostic').textContent")
    assert not page.eval("Boolean(log.querySelector('.diagnostic img'))")
    assert "2/4" in page.eval("log.querySelector('.retry-status').textContent")
    assert page.eval("log.querySelector('.retry-status button').textContent") == "Stop"
    page.eval("view.retry.until = Date.now()-1; drawRetry()")
    assert page.eval("log.querySelector('.retry-countdown').textContent") == "Retrying now"
    # the retried request has answered with nothing said yet: the box holds its place until something is
    show(page, {"type": "retry_end"})
    assert page.eval("Boolean(log.querySelector('.retry-status'))")
    show(page, {"type": "text", "delta": "Recovered answer"})
    assert not page.eval("Boolean(log.querySelector('.retry-status'))")


def test_a_retry_that_fails_again_at_once_keeps_one_box_in_place(page):
    begin(page)
    retry = {"type": "retry", "reason": "stream cut", "detail": "overloaded", "layer": "stream", "max_retries": 5}
    show(page, {**retry, "attempt": 1, "wait_s": 0.2})
    page.eval("window.firstBox = log.querySelector('.retry-status'); window.boxes = 0; "
              "new MutationObserver((changes) => { for (const c of changes) for (const n of c.addedNodes) "
              "if (n.classList?.contains('retry-status')) window.boxes += 1; }).observe(log, {childList: true})")
    # a wait of a fraction of a second is not "in 1s"
    assert page.eval("log.querySelector('.retry-countdown').textContent") == "Retrying now"
    for attempt in (2, 3):
        # the stream opens, which ends the retry for the service, and is cut again before it says anything
        show(page, {"type": "retry_end"})
        assert page.eval("log.querySelector('.retry-status') === window.firstBox")
        show(page, {**retry, "attempt": attempt, "wait_s": 10})
        assert page.eval("log.querySelector('.retry-status') === window.firstBox")
        assert f"{attempt}/5" in page.eval("window.firstBox.textContent")
        assert "overloaded" in page.eval("window.firstBox.querySelector('.diagnostic').textContent")
    assert page.eval("window.boxes") == 0
    # said once: the turn's own line does not repeat it
    assert page.eval("log.textContent.split('Reconnecting').length - 1") == 1
    # a retry that holds takes its box away, without waiting for the model to say something
    show(page, {"type": "retry_end"})
    assert page.eval("Boolean(log.querySelector('.retry-status'))")
    page.wait_for("!log.querySelector('.retry-status') && !view.retry", timeout=6)


def test_network_status_restores_from_hello_and_is_translated(page):
    begin(page)
    page.eval("show({type:'hello',state:{busy:true,project:null,cwd:'/work',queued:[],pending:{},retry:{"
              "layer:'connection',waiting_for_network:true,attempt:7,max_retries:null,"
              "reason:'DNS lookup failed',detail:'DNS lookup failed',retry_at:Date.now()/1000+60}}})")
    page.wait_for("log.querySelector('.retry-status')?.textContent.includes('Waiting for network')")
    assert "7/" not in page.eval("log.querySelector('.retry-status').textContent")
    page.eval("freehandLanguage('zh')")
    page.wait_for("log.querySelector('.retry-status')?.textContent.includes('正在等待网络恢复')")
    assert "DNS lookup failed" in page.eval("log.querySelector('.diagnostic').textContent")
    assert "秒后重试" in page.eval("log.querySelector('.retry-countdown').textContent")
    page.eval("drawHistory([])")
    assert not page.eval("Boolean(view.retry || log.querySelector('.retry-status'))")


def test_transport_fallback_is_visible_and_clears_failed_output(page):
    begin(page)
    show(page, {"type": "text", "delta": "Old transport output"})
    show(page, {"type": "block_end"})
    show(page, {"type": "transport_fallback", "message": "Falling back from WebSockets to HTTPS transport.",
                "detail": "The connection closed"})
    assert "Old transport output" not in page.eval("log.textContent")
    assert "HTTPS" in page.eval("log.querySelector('.transport-warning').textContent")
    show(page, {"type": "text", "delta": "New transport output"})
    assert page.eval("log.querySelectorAll('.transport-warning').length") == 1


def test_final_errors_clear_retry_and_keep_provider_guidance(page):
    begin(page)
    show(page, {"type": "retry", "reason": "busy", "wait_s": 10, "attempt": 1, "max_retries": 5})
    show(page, {"type": "turn_end", "status": "stopped_usage_limit",
                "summary": "Usage limit reached. Manage usage: https://example.com/usage"})
    assert not page.eval("Boolean(log.querySelector('.retry-status'))")
    assert page.eval("log.querySelector('.receipt a').href") == "https://example.com/usage"


def test_terminal_failure_discards_unaccepted_streamed_blocks(page):
    for status in ("error", "stopped_usage_limit", "stopped_refusal", "context_full"):
        begin(page)
        show(page, {"type": "reasoning", "delta": "Unaccepted thought"})
        show(page, {"type": "block_end"})
        show(page, {"type": "text", "delta": "Unaccepted answer"})
        show(page, {"type": "block_end"})
        show(page, {"type": "turn_end", "status": status, "summary": "The provider rejected the response."})
        assert "Unaccepted" not in page.eval("log.textContent")
        assert "The provider rejected the response." in page.eval("log.querySelector('.receipt').textContent")


def test_manual_retry_ends_on_first_response_event_before_text(tmp_path):
    c = control.Controller(session.create(tmp_path, interactive=True), tmp_path)
    try:
        c.busy = True
        c.observe("turn_resume", {})
        c.observe("model_call", {"turn": 2})
        assert c.doing == {"kind": "retrying"} and c.state()["resuming"]
        c.observe("stream", {"event": "response.created", "data": {}})
        assert c.buffer[-1]["type"] == "retry_end"
        assert c.doing == {"kind": "thinking"} and not c.state()["resuming"]
        c.observe("stream", {"event": "response.output_text.delta", "data": {"delta": "Hi"}})
        assert c.doing == {"kind": "writing"}
        assert sum(event["type"] == "retry_end" for event in c.buffer) == 1
    finally:
        c.closed = True


def test_controller_snapshot_keeps_retry_until_progress_or_turn_end(tmp_path):
    c = control.Controller(session.create(tmp_path, interactive=True), tmp_path)
    try:
        c.busy = True
        data = {"attempt": 2, "max_retries": 5, "retry_at": 2000, "reason": "cut", "detail": "explanation"}
        c.observe("retry", data)
        assert c.state()["retry"]["detail"] == "explanation"
        c.observe("stream", {"event": "response.created", "data": {}})
        assert c.state()["retry"] is None and c.buffer[-1]["type"] == "retry_end"
        c.observe("retry", data)
        c.emit({"type": "turn_end", "status": "error"})
        assert c.state()["retry"] is None
    finally:
        c.closed = True


def test_a_retry_is_tinted_and_marked_as_a_notice_is_and_has_no_bar_down_its_side(page):
    begin(page)
    show(page, {"type": "retry", "reason": "stream cut", "detail": "Unexpected end of stream",
                "layer": "stream", "attempt": 1, "max_retries": 5, "wait_s": 10})
    page.wait_for("Boolean(log.querySelector('.retry-status'))")
    look = page.eval("""(() => {
      const box = log.querySelector('.retry-status'), style = getComputedStyle(box);
      return {bar: style.borderLeftWidth, fill: style.backgroundColor, page: getComputedStyle(document.body)
        .backgroundColor, round: parseFloat(style.borderTopLeftRadius), mark: Boolean(box.querySelector('.mark svg.i')),
        words: getComputedStyle(box.querySelector('.retry-label')).color, ink: getComputedStyle($('input')).color,
        first: box.querySelector('.retry-title').firstElementChild.className};
    })()""")
    assert look["bar"] == "0px" and look["fill"] != look["page"] and look["round"] >= 8, look
    assert look["mark"] and look["first"] == "mark" and look["words"] == look["ink"], look


def test_retry_compaction_is_explicit_and_survives_a_failed_click(page):
    page.set_viewport(320, 680)
    event = {"type": "turn_end", "status": "context_full", "turn": 19, "summary": "Context full"}
    history = [{"type": "user", "n": 0, "text": "Check this"}, event]
    timeline.draw(page, history)
    assert not page.eval("Boolean(log.querySelector('.again'))")
    event["retry_compaction"] = True
    timeline.draw(page, history)
    page.eval("freehandLanguage('zh')")
    button = "log.querySelector('.again')"
    page.wait_for(f"{button}?.textContent === '重试压缩并继续'")
    assert page.eval("log.innerText.includes('重试可能产生费用')")
    assert page.eval(f"{button}.getBoundingClientRect().right <= innerWidth")
    page.eval("window.attempts = []; api = (url, body) => new Promise((_, reject) => {"
              "attempts.push(body); window.rejectResume = reject; }); "
              f"{button}.click(); {button}.click()")
    assert page.eval("attempts") == [{"turn": 19}]
    page.eval("rejectResume(new Error('Offline'))")
    page.wait_for(f"!{button}.disabled && {button}.textContent === '重试压缩并继续'")
    show(page, {"type": "turn_resume"})
    assert not page.eval("Boolean(log.querySelector('.compact-retry'))")


def test_recover_compaction_after_tool_and_page_reload(tmp_path, isolated_home, page, monkeypatch, request):
    from browser_ui import review_screenshots
    from fakes import FakeResponses, call, say
    from freehand.runtime.agent import Agent, ModelError
    from test_web_e2e_more import IDLE, send

    model = FakeResponses([[say("Earlier report. " * 1000)],
                           [call("bash", 1, command="echo checked >> checks.txt", description="Check the report")],
                           [say("Check finished")]])
    request.addfinalizer(model.close)
    calls = []
    original = Agent.call_model

    def answer(agent):
        calls.append(agent._compacting)
        if len(calls) == 3:
            raise ModelError(400, "prompt is too long")
        if agent._compacting:
            return {"status": "completed", "output": [] if len(calls) == 4 else [say("Report ready")]}
        return original(agent)

    monkeypatch.setattr(Agent, "call_model", answer)
    session.set_trust(tmp_path, True)
    session.save_setting("compaction", {"keep_recent_tokens": 400, "enabled": False})
    session.save_setting("api_base", model.url)
    page.navigate(page.eval("location.href"))
    page.wait_for("typeof view !== 'undefined' && Boolean(view.overview) && Boolean(log.querySelector('.welcome'))")
    send(page, "Prepare the report")
    page.wait_for(f"{IDLE} && !view.sending && log.innerText.includes('Earlier report')")
    send(page, "Check the saved report")
    page.wait_for(f"{IDLE} && Boolean(log.querySelector('.compact-retry .again'))")
    assert calls == [False, False, False, True]
    before = page.eval("performance.timeOrigin")
    page.call("Page.reload")
    page.wait_for(f"performance.timeOrigin !== {before} && Boolean(document.querySelector('.compact-retry .again'))")
    page.eval("freehandLanguage('zh')")
    page.wait_for("log.querySelector('.again').textContent === '重试压缩并继续'")
    review_screenshots(page, "retry-compaction")
    page.eval("log.querySelector('.again').click()")
    page.wait_for(f"{IDLE} && log.innerText.includes('Check finished')")
    assert calls == [False, False, False, True, True, False]
    assert (tmp_path / "checks.txt").read_text().splitlines() == ["checked"]
    assert page.eval("log.querySelectorAll('.you').length") == 2
    assert not page.eval("Boolean(log.querySelector('.again'))")
