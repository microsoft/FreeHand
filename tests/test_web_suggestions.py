"""Composer suggestions and short running status in a real browser, using only fake/local API responses."""
from __future__ import annotations

import json
import threading

import pytest

import browser_ui as ui
import test_web_timeline as timeline
from freehand import session
from repl_driver import wait_until

page = timeline.page
GHOST = "!$('next-question').hidden"
SWITCH = "#dialog .suggestion-setting .switch"


def setup(page, *, enabled=True, hold=False):
    page.eval("window.suggestionCalls = []; window.suggestionReplies = []; window.realSuggestionApi = api; "
              f"window.holdSuggestions = {str(hold).lower()}; "
              "api = async (path, body) => { if (!path.endsWith('/suggestion')) return realSuggestionApi(path, body); "
              "suggestionCalls.push({path, body}); "
              "if (body.cancel) return {turn:body.turn,status:'cancelled',text:''}; "
              "const result = {turn:body.turn,status:'ready',text:'Add a regression test'}; "
              "if (holdSuggestions) return new Promise(resolve => suggestionReplies.push(() => resolve(result))); "
              "return result; }; "
              "view.session = 'suggestion-test'; "
              f"setState({{id:view.session,model:'fake',project:null,next_question:{str(enabled).lower()},"
              "suggestion_turn:'one',busy:false}); $('input').focus()")


def pause(page):
    page.eval("new Promise(resolve => setTimeout(resolve, 400))")


def test_no_request_by_default_while_busy_or_with_a_draft_and_settings_require_cost_consent(page):
    setup(page, enabled=False)
    pause(page)
    assert page.eval("suggestionCalls.length") == 0
    page.eval("setInput('my draft'); grow(); setState({...view.state,next_question:true})")
    pause(page)
    assert page.eval("suggestionCalls.length") == 0 and not page.eval(GHOST)
    page.eval("setInput(''); grow(); setState({...view.state,busy:true});")
    pause(page)
    assert page.eval("suggestionCalls.length") == 0
    page.eval("view.session = null; setState(null); void openSettings('defaults')")
    page.wait_for(f"Boolean(document.querySelector('{SWITCH}'))")
    assert page.eval(f"document.querySelector('{SWITCH}').getAttribute('aria-checked')") == "false"
    ui.click(page, SWITCH)
    page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    warning = page.eval("document.querySelector('dialog.stacked').textContent")
    assert "may increase your costs" in warning and "separate request" in warning
    assert session.read_settings().get("next_question") is None
    ui.key(page, "Escape")
    assert session.read_settings().get("next_question") is None
    ui.click(page, SWITCH)
    page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    ui.review_screenshots(page, "next-question-cost-warning")
    ui.click(page, "dialog.stacked .btn.ink")
    page.wait_for(f"document.querySelector('{SWITCH}').getAttribute('aria-checked') === 'true'")
    assert session.read_settings()["next_question"] is True
    ui.review_screenshots(page, "next-question-settings")


def test_gray_suggestion_is_not_a_draft_and_only_tab_or_right_accept_without_sending(page):
    setup(page)
    page.wait_for(GHOST)
    assert page.eval("$('input').value") == ""
    assert page.eval("drafts[draftKey()] || ''") == ""
    assert page.eval("document.querySelectorAll('#log .say, #log .you').length") == 0
    ui.key(page, "Enter")
    assert page.eval("$('input').value") == "" and page.eval(GHOST)
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel).length") == 1
    ui.review_screenshots(page, "next-question-ghost")
    page.set_viewport(390, 844)
    assert page.eval("$('next-question').getBoundingClientRect().right <= $('composer').getBoundingClientRect().right")
    ui.review_screenshots(page, "next-question-mobile")
    page.set_viewport(1280, 900)
    for index, key in enumerate(("Tab", "ArrowRight")):
        if index:
            page.eval(f"setInput(''); grow(); setState({{...view.state,suggestion_turn:'accept-{index}'}})")
            page.wait_for(GHOST)
        ui.key(page, key)
        assert page.eval("$('input').value") == "Add a regression test"
        assert page.eval("drafts[draftKey()]") == "Add a regression test"
        assert not page.eval(GHOST)
        assert page.eval("document.querySelectorAll('#log .you').length") == 0
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel).length") == 2


def test_clearing_typed_text_restores_the_same_suggestion_without_another_request(page):
    setup(page)
    page.wait_for(GHOST)
    for text in ("my own question", "/help"):
        page.call("Input.insertText", {"text": text})
        assert not page.eval(GHOST) and page.eval("$('input').value") == text
        page.eval("$('input').select(); document.execCommand('delete')")
        assert page.eval(GHOST) and page.eval("$('input').value") == ""
        assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    pause(page)
    assert page.eval("suggestionCalls.length") == 1


def test_sending_typed_text_does_not_restore_the_old_suggestion_while_waiting(page):
    setup(page)
    page.wait_for(GHOST)
    page.call("Input.insertText", {"text": "my own question"})
    page.eval("const original = api; api = (path, body) => path.endsWith('/message') "
              "? new Promise(resolve => window.finishSend = resolve) : original(path, body)")
    ui.key(page, "Enter")
    page.wait_for("Boolean(window.finishSend)")
    assert page.eval("$('input').value") == "" and not page.eval(GHOST)
    page.eval("finishSend({result:'started'})")
    page.wait_for("!view.sending")
    assert not page.eval(GHOST)


def test_ime_temporarily_hides_suggestions_and_escape_dismisses_them(page):
    setup(page)
    page.wait_for(GHOST)
    # The IME confirmation key and Shift-Tab are never suggestion acceptance shortcuts.
    page.eval("$('input').dispatchEvent(new KeyboardEvent('keydown', {key:'Tab',isComposing:true,bubbles:true}))")
    assert page.eval("$('input').value") == ""
    page.eval("$('input').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight',keyCode:229,bubbles:true}))")
    assert page.eval("$('input').value") == ""
    page.eval("$('input').dispatchEvent(new Event('compositionstart'))")
    assert not page.eval(GHOST)
    page.eval("setState({...view.state})")
    assert not page.eval(GHOST)
    page.eval("$('input').dispatchEvent(new Event('compositionend'))")
    assert page.eval(GHOST)
    assert page.eval("suggestionCalls.length") == 1
    ui.key(page, "Escape")
    assert not page.eval(GHOST) and page.eval("$('input').value") == ""
    assert page.eval("suggestionCalls.filter(c => c.body.cancel).length") == 1
    page.eval("setInput(''); grow(); setState({...view.state,suggestion_turn:'popup'})")
    page.wait_for(GHOST)
    page.eval("window.pickedSuggestion = ''; showPopup([{key:'/help',detail:'help'}], item => { "
              "pickedSuggestion = item.key; hidePopup(); })")
    ui.key(page, "Tab")
    assert page.eval("pickedSuggestion") == "/help" and page.eval("$('input').value") == ""
    assert not page.eval(GHOST)


def test_late_responses_cannot_replace_typing_or_cross_turns_or_sessions(page):
    setup(page, hold=True)
    page.wait_for("suggestionReplies.length === 1")
    page.call("Input.insertText", {"text": "do not replace this"})
    page.eval("suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST) and page.eval("$('input').value") == "do not replace this"
    page.eval("setInput(''); grow(); setState({...view.state,suggestion_turn:'old'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("setState({...view.state,suggestion_turn:'new'})")
    page.wait_for("suggestionReplies.length === 2")
    page.eval("suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("suggestionReplies.shift()()")
    page.wait_for(GHOST)
    page.eval("setState({...view.state,suggestion_turn:'leaving'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("clearSession(); suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST) and page.eval("view.session") is None
    assert not page.eval("suggestionCalls.some(c => c.body.cancel && c.body.turn === 'leaving')")
    # Page close/reload still cancels an in-flight request.
    page.eval("view.session = 'suggestion-test'; "
              "setState({id:'suggestion-test',model:'fake',project:null,next_question:true,"
              "suggestion_turn:'unloading',busy:false})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("dispatchEvent(new PageTransitionEvent('pagehide')); suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    assert page.eval("suggestionCalls.some(c => c.body.cancel && c.body.turn === 'unloading')")


def test_attachments_cancel_and_stale_sse_results_are_ignored_and_render_as_text(page):
    setup(page, hold=True)
    page.wait_for("suggestionReplies.length === 1")
    page.eval("view.files.push({name:'test.txt',text:'contents'}); drawThumbs(); suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("view.files = []; drawThumbs(); holdSuggestions = false; "
              "setState({...view.state,suggestion_turn:'markup'})")
    page.wait_for(GHOST)
    page.eval("show({type:'suggestion',turn:'wrong',status:'ready',text:'wrong turn'})")
    assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    page.eval("show({type:'suggestion',turn:'markup',status:'ready',text:'<img src=x onerror=alert(1)>'})")
    assert page.eval("$('next-question-text').textContent") == "<img src=x onerror=alert(1)>"
    assert page.eval("$('next-question-text').children.length") == 0
    page.eval("setState({...view.state,next_question:false})")
    assert not page.eval(GHOST)


def test_global_consent_and_mobile_layout_for_next_question(page, tmp_path):
    session.set_trust(tmp_path, True)
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    page.wait_for("Boolean(view.session && view.state)")
    sid = page.eval("view.session")
    page.eval("void openSettings('defaults')")
    page.wait_for(f"Boolean(document.querySelector('{SWITCH}'))")
    assert not page.eval("Boolean(document.querySelector('.suggestion-scope'))")
    config = session.sessions_dir() / sid / "config.json"
    original = config.read_bytes()
    ui.click(page, SWITCH)
    page.wait_for("Boolean(document.querySelector('dialog.stacked[open]'))")
    assert "all conversations" in page.eval("document.querySelector('dialog.stacked').textContent")
    ui.click(page, "dialog.stacked .btn.ink")
    page.wait_for(f"document.querySelector('{SWITCH}').getAttribute('aria-checked') === 'true'")
    page.wait_for("view.state.next_question === true")
    assert session.read_settings()["next_question"] is True and config.read_bytes() == original
    ui.click(page, SWITCH)
    page.wait_for("view.state.next_question === false")
    assert session.read_settings()["next_question"] is False and config.read_bytes() == original
    page.set_viewport(390, 844)
    assert page.eval("document.querySelector('.suggestion-setting').scrollWidth "
                     "<= document.querySelector('.suggestion-setting').clientWidth")
    ui.review_screenshots(page, "next-question-mobile")


@pytest.mark.parametrize("progress_updates", [False, True])
def test_description_drives_live_status_without_reasoning_and_stops_cleanly(page, progress_updates):
    page.eval(f"setState({{progress_updates:{str(progress_updates).lower()},"
              "busy:true,model:'fake',since:Date.now()/1000,project:null}); "
              "show({type:'user',text:'test',n:0}); show({type:'model_call'}); "
              "show({type:'tool_start',name:'bash',args:{command:'pytest -q',description:'检查回归测试'}})")
    head = "document.querySelector('.turn.live > summary')"
    page.wait_for(f"{head}?.textContent.includes('检查回归测试')")
    assert "pytest -q" not in page.eval(f"{head}.textContent")
    assert page.eval("document.querySelector('[data-kind=tool] > summary').title") == "检查回归测试"
    ui.review_screenshots(page, "tool-description-running")
    page.eval("setState({...view.state,stopping:true})")
    page.wait_for(f"{head}.textContent.includes('Stopping')")
    page.eval("setState({...view.state,stopping:false}); "
              "show({type:'tool_end',ok:true,status:'0.1s',output:'passed'})")
    page.eval("show({type:'model_call'}); setState({...view.state}); tick()")
    assert page.eval(f"{head}.textContent").startswith("Thinking")
    assert not page.eval(f"{head}.title")
    for description in ("", 123, {"bad": "type"}, "  "):
        page.eval("show({type:'tool_start',name:'bash',args:{command:'printf test',description:"
                  + json.dumps(description) + "}})")
        assert page.eval(f"{head}.querySelector('.shimmer').textContent") == "Working"
        assert "printf test" in page.eval("log.querySelector('.turn.live .body').textContent")
        assert "检查回归测试" not in page.eval(f"{head}.textContent")
        page.eval("show({type:'tool_end',ok:true,status:'0.1s',output:'ok'})")
    page.eval("show({type:'tool_start',name:'read_image',args:{}})")
    assert page.eval(f"{head}.querySelector('.shimmer').textContent") == "Working"
    page.eval("show({type:'tool_end',ok:true,status:'0.1s',output:'ok'})")
    page.eval("show({type:'tool_start',name:'bash',args:{command:'git diff',description:'复查最终改动'}})")
    assert "复查最终改动" in page.eval(f"{head}.textContent")
    assert "检查回归测试" not in page.eval(f"{head}.textContent")
    page.eval("show({type:'tool_end',ok:true,status:'0.01s',output:'ok'})")
    assert page.eval(f"{head}.textContent").startswith("Thinking")
    page.eval("show({type:'model_call'}); new Promise(resolve => setTimeout(resolve, 1200))")
    assert page.eval(f"{head}.textContent").startswith("Thinking")
    assert "复查最终改动" in page.eval("log.querySelector('.turn.live').textContent")
    page.eval("show({type:'turn_end',status:'replied',summary:''}); setState({...view.state,busy:false})")
    page.wait_for("!document.querySelector('.turn.live')")
    assert "复查最终改动" not in page.eval("document.querySelector('.turn > summary').textContent")
    page.eval("setState({...view.state,busy:true}); show({type:'user',text:'next turn',n:1}); "
              "show({type:'model_call'}); tick()")
    assert page.eval(f"{head}.textContent").startswith("Thinking")
    page.eval("clearSession(); tick()")
    assert not page.eval("view.tool || log.querySelector('.turn.live')")


def test_model_generated_status_and_suggestion_are_not_translated_as_interface_labels(page):
    setup(page)
    page.wait_for(GHOST)
    page.eval("show({type:'suggestion',turn:'one',status:'ready',text:'Continue'}); freehandLanguage('zh')")
    pause(page)
    assert page.eval("$('next-question-text').textContent") == "Continue"
    page.eval("setState({...view.state,busy:true}); show({type:'user',text:'test',n:0}); "
              "show({type:'tool_start',name:'bash',args:{command:'pytest -q',description:'Working'}})")
    head = "document.querySelector('.turn.live > summary .model-status')"
    page.wait_for(f"Boolean({head})")
    pause(page)
    assert page.eval(f"{head}.textContent") == "Working"



def test_accepted_suggestion_returns_when_draft_is_cleared_without_another_request(page):
    setup(page)
    page.wait_for(GHOST)
    for key in ("Tab", "ArrowRight", "Tab"):
        ui.key(page, key)
        assert page.eval("$('input').value") == "Add a regression test"
        assert not page.eval(GHOST)
        # Exercise the actual editor's delete event, not only the programmatic input helper.
        page.eval("$('input').focus(); $('input').select(); document.execCommand('delete')")
        page.wait_for(GHOST)
        assert page.eval("$('input').value") == ""
        assert page.eval("drafts[draftKey()] || ''") == ""
    pause(page)
    assert page.eval("suggestionCalls.length") == 1
    assert page.eval("document.querySelectorAll('#log .you').length") == 0
    ui.key(page, "Escape")
    page.eval("setInput('my question'); grow(); setInput(''); grow(); "
              "setState({...view.state})")
    pause(page)
    assert not page.eval(GHOST)
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel).length") == 1


def test_accepted_suggestion_does_not_return_after_a_turn_or_session_change_or_attachment(page):
    setup(page)
    page.wait_for(GHOST)
    ui.key(page, "Tab")
    page.eval("setState({...view.state,busy:true}); setInput(''); grow()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("setState({...view.state,busy:false,suggestion_turn:'two'})")
    page.wait_for(GHOST)
    ui.key(page, "Tab")
    page.eval("view.files.push({name:'test.txt',text:'contents'}); drawThumbs(); "
              "setInput(''); grow(); view.files = []; drawThumbs()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("setState({...view.state,suggestion_turn:'three'})")
    page.wait_for(GHOST)
    ui.key(page, "Tab")
    page.eval("clearSession(); setInput(''); grow()")
    pause(page)
    assert not page.eval(GHOST)


def test_reloading_history_uses_only_a_still_running_tool_description(page):
    page.eval("drawHistory([{type:'user',text:'first',n:0}, "
              "{type:'tool',name:'bash',args:{command:'pytest',description:'检查回归测试'},done:true,ok:true}, "
              "{type:'turn_end',status:'done',summary:''}, {type:'user',text:'second',n:1}, "
              "{type:'tool',name:'bash',args:{command:'git diff',description:'复查最终改动'},done:true,ok:true}], true); "
              "setState({busy:true,model:'fake',project:null}); tick()")
    head = "document.querySelector('.turn.live > summary')"
    assert page.eval(f"{head}.textContent").startswith("Thinking")
    assert "复查最终改动" in page.eval("log.querySelector('.turn.live').textContent")
    page.eval("drawHistory([{type:'user',text:'second',n:1}, {type:'tool',name:'bash',"
              "args:{command:'git diff',description:'复查最终改动'},done:false}], true); tick()")
    assert "复查最终改动" in page.eval(f"{head}.textContent")
    page.eval("drawHistory([{type:'user',text:'different session',n:0}], true); tick()")
    assert page.eval(f"{head}.textContent").startswith("Thinking")


def test_pagehide_cancels_a_detached_attempt_only_if_still_pending(page):
    setup(page, hold=True)
    page.wait_for("suggestionReplies.length === 1")
    page.eval("clearSession()")
    assert page.eval("suggestionCalls.length") == 1
    page.eval("dispatchEvent(new PageTransitionEvent('pagehide')); suggestionReplies.shift()()")
    assert page.eval("suggestionCalls.filter(c => c.path === '/api/sessions/suggestion-test/suggestion' "
                     "&& c.body.turn === 'one' && c.body.cancel && c.body.pending_only).length") == 1
    assert not page.eval(GHOST)


def test_clearing_a_draft_after_switching_back_restores_the_ready_suggestion(page):
    setup(page)
    page.wait_for(GHOST)
    page.call("Input.insertText", {"text": "my own question"})
    page.eval("window.returnState = {...view.state}; clearSession()")
    page.eval("view.session = 'suggestion-test'; bringDraft(); setState(returnState)")
    assert not page.eval(GHOST) and page.eval("$('input').value") == "my own question"
    page.eval("$('input').focus(); $('input').select(); document.execCommand('delete')")
    assert page.eval(GHOST) and page.eval("$('next-question-text').textContent") == "Add a regression test"
    pause(page)
    assert page.eval("suggestionCalls.length") == 1


def test_switching_away_preserves_inflight_and_ready_suggestions_without_leaking(page):
    setup(page)
    page.wait_for(GHOST)
    page.eval("window.returnState = {...view.state}; clearSession()")
    assert not page.eval(GHOST)
    assert page.eval("suggestionCalls.filter(c => c.body.cancel).length") == 0
    page.eval("view.session = 'suggestion-test'; setState(returnState)")
    page.wait_for(GHOST)
    assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    assert page.eval("$('input').value") == ""
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel && c.body.turn === 'one').length") == 1
    # Escape is deliberately different from navigation: it dismisses even a completed cached result.
    ui.key(page, "Escape")
    assert page.eval("suggestionCalls.filter(c => c.body.cancel).length") == 1

    # Return BEFORE the in-flight response arrives: same attempt completes without starting a second request.
    page.eval("holdSuggestions = true; setState({...returnState, suggestion_turn:'before-reply'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("window.freehandSuggestions.leave(); view.session = 'other-session'; "
              "setState({...returnState, id:'other-session', suggestion_turn:null}); "
              "window.freehandSuggestions.resume()")
    assert not page.eval(GHOST)
    assert not page.eval("suggestionCalls.some(c => c.body.cancel && c.body.turn === 'before-reply')")
    page.eval("window.freehandSuggestions.leave(); view.session = 'suggestion-test'; "
              "setState({...returnState, suggestion_turn:'before-reply'}); window.freehandSuggestions.resume()")
    pause(page)
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel && c.body.turn === 'before-reply').length") == 1
    page.eval("suggestionReplies.shift()()")
    page.wait_for(GHOST)
    assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel && c.body.turn === 'before-reply').length") == 1

    # Return AFTER the in-flight response finishes while viewing B (which has its own suggestion):
    # A's result never leaks into B, and returning to A reuses A's cached result without a second request.
    page.eval("setState({...returnState, suggestion_turn:'after-reply'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("window.freehandSuggestions.leave(); view.session = 'other-session'; "
              "setState({...returnState, id:'other-session', suggestion_turn:'other-turn'}); "
              "window.freehandSuggestions.resume()")
    page.wait_for("suggestionReplies.length === 2")
    page.eval("suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("window.freehandSuggestions.leave(); view.session = 'suggestion-test'; "
              "setState({...returnState, suggestion_turn:'after-reply'}); window.freehandSuggestions.resume()")
    page.wait_for(GHOST)
    assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel && c.body.turn === 'after-reply').length") == 1
    page.eval("suggestionReplies.shift()()")
    pause(page)
    assert page.eval("$('next-question-text').textContent") == "Add a regression test"
    assert page.eval("suggestionCalls.filter(c => !c.body.cancel && c.body.turn === 'other-turn').length") == 1

    # Leaving BEFORE the debounce submits must not start a background request.
    page.eval("setState({...returnState, suggestion_turn:'before-submit'}); clearSession()")
    pause(page)
    assert not page.eval("suggestionCalls.some(c => c.body.turn === 'before-submit')")

    # Returning to A when its composer already has a draft must not show the kept suggestion.
    page.eval("view.session = 'suggestion-test'; setState({...returnState, suggestion_turn:'ineligible-return'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("clearSession(); drafts['suggestion-test'] = 'already typing'; "
              "view.session = 'suggestion-test'; bringDraft(); "
              "setState({...returnState, suggestion_turn:'ineligible-return'}); suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST) and page.eval("$('input').value") == "already typing"
    page.eval("setInput(''); grow()")

    # Returning to a newer turn, deleting/forgetting the session, or disabling Next question discards cleanly.
    page.eval("setState({...returnState, suggestion_turn:'stale-turn'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("clearSession()")
    page.eval("view.session = 'suggestion-test'; setState({...returnState, suggestion_turn:'fresh-turn'})")
    page.wait_for("suggestionReplies.length === 2")
    page.eval("suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    page.eval("setState({...returnState, suggestion_turn:'fresh-turn', next_question:false}); "
              "suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)
    assert page.eval("suggestionCalls.some(c => c.body.cancel && c.body.turn === 'fresh-turn')")

    page.eval("setState({...returnState, suggestion_turn:'deleted-turn'})")
    page.wait_for("suggestionReplies.length === 1")
    page.eval("window.freehandSuggestions.forget('suggestion-test'); suggestionReplies.shift()()")
    pause(page)
    assert not page.eval(GHOST)


def test_real_session_switch_keeps_inflight_suggestion_until_return(page, tmp_path):
    from fakes import FakeResponses, say

    session.set_trust(tmp_path, True)
    session.save_setting("session_titles", "off")
    started1, release1 = threading.Event(), threading.Event()
    started2, release2 = threading.Event(), threading.Event()
    started3, release3 = threading.Event(), threading.Event()

    def gated(started, release, reply):
        def respond(_body):
            started.set()
            release.wait(10)
            return [say(reply)]
        return respond

    srv = FakeResponses([
        [say("First reply")],
        gated(started1, release1, "Run the regression suite"),
        [say("Second reply")],
        gated(started2, release2, "Check the diff"),
        [say("Third reply")],
        gated(started3, release3, "Update the docs"),
    ])
    session.save_setting("api_base", srv.url)
    session.save_setting("next_question", True)
    try:
        first = page.eval("api('/api/sessions', {}).then(made => made.id)")
        second = page.eval("api('/api/sessions', {}).then(made => made.id)")

        # 1. Switch A -> B while suggestion is in-flight, return to A BEFORE response arrives.
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        page.eval("api(at('message'), {text:'First task'}).then(() => true)")
        assert started1.wait(10)
        page.eval(f"openSession({json.dumps(second)}).then(() => true)")
        assert not page.eval(GHOST)
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        release1.set()
        page.wait_for(GHOST)
        assert page.eval("$('next-question-text').textContent") == "Run the regression suite"
        assert len(srv.requests) == 2

        # 2. Switch A -> B while suggestion is in-flight, response finishes while viewing B -> no leak, cached on A.
        page.eval("api(at('message'), {text:'Second task'}).then(() => true)")
        assert started2.wait(10)
        page.eval(f"openSession({json.dumps(second)}).then(() => true)")
        release2.set()
        cached_file = session.sessions_dir() / first / ".state" / "suggestion.json"
        wait_until(
            lambda: cached_file.exists() and json.loads(cached_file.read_text()).get("status") == "ready"
            and json.loads(cached_file.read_text()).get("text") == "Check the diff",
            what="the background suggestion to finish while viewing another conversation",
        )
        pause(page)
        assert not page.eval(GHOST)
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        page.wait_for(GHOST)
        assert page.eval("$('next-question-text').textContent") == "Check the diff"
        assert len(srv.requests) == 4

        # 3. Leave A BEFORE the 250ms debounce submits -> does not start a model request in the background.
        prev_turn = page.eval("view.state.suggestion_turn")
        page.eval("api(at('config'), {key:'next_question', value:false})"
                  ".then(r => { setState(r.state); return true; })")
        page.eval("api(at('message'), {text:'Third task'}).then(() => true)")
        page.wait_for(f"Boolean(view.state && !view.state.busy && view.state.suggestion_turn "
                      f"&& view.state.suggestion_turn !== {json.dumps(prev_turn)})")
        assert len(srv.requests) == 5
        page.eval(f"api(at('config'), {{key:'next_question', value:true}}).then(r => {{ "
                  f"setState(r.state); return openSession({json.dumps(second)}); }})")
        pause(page)
        assert len(srv.requests) == 5 and not page.eval(GHOST)

        # 4. Disabling Next question after returning cancels/discards the in-flight attempt cleanly.
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        assert started3.wait(10)
        page.eval(f"openSession({json.dumps(second)}).then(() => true)")
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        page.eval("api(at('config'), {key:'next_question', value:false})"
                  ".then(r => { setState(r.state); return true; })")
        release3.set()
        pause(page)
        assert not page.eval(GHOST)
        assert len(srv.requests) == 6
    finally:
        release1.set()
        release2.set()
        release3.set()
        srv.close()


def test_real_session_navigation_and_reload_reuse_the_same_model_result(page, tmp_path):
    from fakes import FakeResponses, say

    session.set_trust(tmp_path, True)
    session.save_setting("session_titles", "off")
    srv = FakeResponses([[say("First reply")], [say("Add a regression test")],
                         [say("Second reply")], [say("Review the changes")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("next_question", True)
    try:
        first = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        page.eval("api(at('message'), {text:'First task'}).then(() => true)")
        page.wait_for(GHOST)
        assert page.eval("$('next-question-text').textContent") == "Add a regression test"
        second = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(second)}).then(() => true)")
        page.eval("api(at('message'), {text:'Second task'}).then(() => true)")
        page.wait_for(GHOST)
        assert page.eval("$('next-question-text').textContent") == "Review the changes"
        assert len(srv.requests) == 4
        for sid, suggestion in ((first, "Add a regression test"), (second, "Review the changes")):
            page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
            page.wait_for(GHOST)
            assert page.eval("$('next-question-text').textContent") == suggestion
            assert page.eval("$('input').value") == ""
            assert len(srv.requests) == 4
        page.eval("dispatchEvent(new PageTransitionEvent('pagehide'))")
        page.call("Page.reload")
        page.wait_for("Boolean(window.freehandSuggestions && document.getElementById('next-question') "
                      "&& !document.getElementById('next-question').hidden)")
        assert page.eval("$('next-question-text').textContent") == "Review the changes"
        assert len(srv.requests) == 4
        ui.key(page, "Escape")
        page.wait_for("$('next-question').hidden")
        page.eval(f"openSession({json.dumps(first)}).then(() => true)")
        page.wait_for(GHOST)
        page.eval(f"openSession({json.dumps(second)}).then(() => true)")
        pause(page)
        assert not page.eval(GHOST)
        assert len(srv.requests) == 4
    finally:
        srv.close()



def test_clicking_suggestion_area_only_focuses_editor_on_desktop_and_mobile(page):
    setup(page)
    page.wait_for(GHOST)
    for width, height in ((1280, 900), (390, 844)):
        page.set_viewport(width, height)
        page.eval("$('input').blur()")
        x, y = page.eval("(() => { const r = $('next-question-text').getBoundingClientRect(); "
                         "return [r.left + 10, r.top + r.height / 2]; })()")
        for kind in ("mousePressed", "mouseReleased"):
            page.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y,
                                                   "button": "left", "clickCount": 1})
        assert page.eval("document.activeElement === $('input')")
        assert page.eval("$('input').value") == ""
        assert page.eval("drafts[draftKey()] || ''") == ""
        assert page.eval(GHOST)
    # The hint is neither a focusable button nor an alternate keyboard/click acceptance path.
    page.eval("$('next-question').click()")
    assert page.eval("$('input').value") == ""
    assert page.eval("$('next-question').tabIndex") == -1
    assert page.eval("$('input').getAttribute('aria-describedby')") == "next-question-text"
    ui.key(page, "ArrowRight")
    assert page.eval("$('input').value") == "Add a regression test"
    assert page.eval("$('input').getAttribute('aria-describedby')") is None
    assert page.eval("suggestionCalls.length") == 1


def test_a_suggestion_leaves_the_placeholder_in_the_language_of_the_page(page):
    page.eval("$('input').placeholder = '问个问题'")          # as the page sets it once it knows the language
    setup(page)
    page.wait_for(GHOST)
    hidden = "getComputedStyle($('input'), '::placeholder').color === 'rgba(0, 0, 0, 0)'"
    assert page.eval(hidden)                               # the suggestion stands in its place
    page.eval("setInput('mine'); grow()")
    page.wait_for(f"!({GHOST})")
    page.eval("setInput(''); setState({...view.state, next_question: false}); grow()")
    assert page.eval("$('input').placeholder") == "问个问题" and not page.eval(hidden)


def test_live_phases_follow_language_and_keep_one_clock(page):
    page.eval("setState({busy:true,model:'fake',project:null}); show({type:'user',text:'check',n:0}); "
              "show({type:'model_call'}); freehandLanguage('zh')")
    line = "log.querySelector('.turn.live .shimmer')"
    clock = page.eval("view.turnStart")
    page.wait_for(f"{line}.textContent === '思考中'")
    assert page.eval("freehandI18n.tr('Thinking')") == "思考强度"
    page.eval("show({type:'text',delta:'Checking'}); tick()")
    page.wait_for(f"{line}.textContent === '正在回复'")
    page.eval("show({type:'tool_start',name:'bash',args:{command:'true',description:'Thinking'}})")
    page.wait_for(f"{line}.textContent === 'Thinking' && {line}.classList.contains('model-status')")
    page.eval("show({type:'tool_end',ok:true,status:'0.1s',output:'ok'})")
    page.wait_for(f"{line}.textContent === '思考中'")
    page.eval("freehandLanguage('en')")
    page.wait_for(f"{line}.textContent === 'Thinking'")
    assert page.eval("view.turnStart") == clock and clock
