"""Composer intent is explicit: steer now or wait for a separate turn, with the keys beside the input."""
from __future__ import annotations

import json
import sys

import pytest

import browser_ui as ui
import test_web_timeline as timeline
from freehand import session, workbench_state

page = timeline.page


def test_new_session_carries_the_text_and_image_draft_and_calls_on_open_once(page, tmp_path):
    session.set_trust(tmp_path, True)
    page.eval("""
        const originalDraft = draftKey(), openedIds = [];
        const imageURL = document.createElement('canvas').toDataURL();
        view.images = [{name: 'draft.png', url: imageURL, data: imageURL.split(',')[1]}];
        setInput('Unsent draft'); grow();
    """)
    assert page.eval("!view.session && hasDraft(originalDraft)")
    assert page.eval("ensureSession(id => openedIds.push(id))")
    sid = page.eval("view.session")
    assert sid and page.eval("openedIds") == [sid]
    assert page.eval("input.value") == "Unsent draft"
    assert page.eval("view.images.length === 1 && view.images[0].url === imageURL")
    assert page.eval("drafts[view.session] === input.value && draftImages[view.session][0].url === imageURL")
    assert not page.eval("hasDraft(originalDraft)")


@pytest.mark.parametrize("reload_before_save", [False, True])
def test_editing_the_oldest_draft_keeps_it_when_the_next_draft_is_saved(page, reload_before_save):
    first = page.eval("draftKey()")
    stored = {first: "first", **{f"chat-{i}": "older" for i in range(2, 41)}}
    page.eval(f"localStorage.setItem('freehand.drafts', JSON.stringify({json.dumps(stored)}))")
    assert page.eval("freehandStorage.flush()")
    page.eval("setInput('just edited'); grow(); saveDrafts()")
    assert page.eval("freehandStorage.flush()")
    if reload_before_save:
        page.navigate(page.eval("location.href"))
        page.wait_for("input.value === 'just edited'")
    page.eval("drafts['chat-41'] = 'latest'; draftsTouched.add('chat-41'); saveDrafts()")
    assert page.eval("freehandStorage.flush()")
    saved = json.loads(workbench_state.read()["freehand.drafts"])
    assert len(saved) == 40
    assert saved.get(first) == "just edited"
    assert "chat-2" not in saved and saved["chat-41"] == "latest"


def paste_link(page, html, text, initial="", start=None):
    return page.eval("""(() => {
      const transfer = new DataTransfer();
      transfer.setData('text/html', HTML);
      transfer.setData('text/plain', TEXT);
      setInput(INITIAL);
      const at = START === null ? input.value.length : START;
      input.setSelectionRange(at, at);
      const event = new ClipboardEvent('paste', {clipboardData: transfer, bubbles: true, cancelable: true});
      input.dispatchEvent(event);
      return {prevented: event.defaultPrevented, value: input.value, caret: input.selectionStart};
    })()""".replace("HTML", json.dumps(html)).replace("TEXT", json.dumps(text))
                     .replace("INITIAL", json.dumps(initial)).replace("START", json.dumps(start)))


def test_pasting_copied_links_shows_urls_without_changing_other_rich_text(page):
    cases = [
        ('<a href="https://example.com/docs?q=1">Example docs</a>', 'Example docs',
         'https://example.com/docs?q=1'),
        ('<meta charset="utf-8"><a href="https://example.com/a%20b">Example address</a>', 'Example address',
         'https://example.com/a%20b'),
        ('<a href="mailto:person@example.com">Email person</a>', 'Email person', 'mailto:person@example.com'),
        ('<a href="https://example.com">Example</a>', 'Example', 'https://example.com'),
    ]
    for html, plain, expected in cases:
        result = paste_link(page, html, plain, initial='Read ', start=5)
        assert result == {"prevented": True, "value": "Read " + expected, "caret": 5 + len(expected)}

    for html, plain in [
        ('<p>Read <a href="https://example.com">the documentation</a> carefully</p>',
         'Read the documentation carefully'),
        ('<a href="https://example.com/one">One</a><a href="https://example.com/two">Two</a>', 'OneTwo'),
        ('<a href="https://example.com">Example</a>', 'Different label'),
        ('<a href="https://example.com">Example</a><p>More detail</p>', 'ExampleMore detail'),
        ('<a href="https://example.com">Line one\nLine two</a>', 'Line one\nLine two'),
        ('<a href="javascript:alert(1)">Example</a>', 'Example'),
    ]:
        result = paste_link(page, html, plain)
        assert result["prevented"] is False, (html, result)


def test_paste_shortcut_inserts_the_copied_link_address_and_saves_the_draft(page):
    page.call("Browser.grantPermissions", {"origin": page.eval("location.origin"),
               "permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"]})
    page.call("Page.bringToFront")
    page.eval("input.focus()")
    written = page.eval("""(async () => {
      const item = new ClipboardItem({
        'text/plain': new Blob(['Example docs'], {type: 'text/plain'}),
        'text/html': new Blob(['<a href="https://example.com/keyboard">Example docs</a>'],
          {type: 'text/html'}),
      });
      await navigator.clipboard.write([item]);
      return true;
    })()""")
    assert written
    page.eval("setInput(''); input.focus()")
    if sys.platform == "darwin":
        # DevTools key events bypass macOS menu shortcuts, so include the native editing command for Cmd+V.
        key = {"key": "v", "code": "KeyV", "windowsVirtualKeyCode": 86, "modifiers": 4}
        page.call("Input.dispatchKeyEvent", {**key, "type": "rawKeyDown", "commands": ["Paste"]})
        page.call("Input.dispatchKeyEvent", {**key, "type": "keyUp"})
    else:
        ui.key(page, "v", modifiers=2)
    page.wait_for("input.value === 'https://example.com/keyboard'")
    page.wait_for("JSON.parse(localStorage.getItem('freehand.drafts') || '{}')[draftKey()] === "
                  "'https://example.com/keyboard'")
    assert page.eval("freehandStorage.flush()")
    saved = workbench_state.read().get("freehand.drafts", "{}")
    assert json.loads(saved)[page.eval("draftKey()")] == "https://example.com/keyboard"


def test_a_file_paste_still_attaches_instead_of_inserting_a_link(page):
    page.eval("""(() => {
      window.pastedFiles = null;
      window.originalAttach = attach;
      attach = files => { pastedFiles = files; };
      const transfer = new DataTransfer();
      transfer.items.add(new File(['notes'], 'notes.txt', {type: 'text/plain'}));
      transfer.setData('text/html', '<a href="https://example.com">Example</a>');
      transfer.setData('text/plain', 'Example');
      const event = new ClipboardEvent('paste', {clipboardData: transfer, bubbles: true, cancelable: true});
      input.dispatchEvent(event);
    })()""")
    assert page.eval("pastedFiles.length === 1 && pastedFiles[0].name === 'notes.txt'")
    assert page.eval("input.value") == ""
    page.eval("attach = originalAttach")


def test_a_copied_link_replaces_only_the_selected_draft_text(page):
    result = page.eval("""(() => {
      const transfer = new DataTransfer();
      transfer.setData('text/html', '<a href="https://example.com">Example</a>');
      transfer.setData('text/plain', 'Example');
      setInput('before label after');
      input.setSelectionRange(7, 12);
      const event = new ClipboardEvent('paste', {clipboardData: transfer, bubbles: true, cancelable: true});
      input.dispatchEvent(event);
      return {value: input.value, caret: input.selectionStart};
    })()""")
    assert result == {"value": "before https://example.com after", "caret": 7 + len("https://example.com")}


def test_enter_steers_and_modified_enter_queues_without_breaking_ime_or_newlines(page):
    page.eval("window.intents = []; window.originalSend = send; send = mode => intents.push(mode)")
    page.eval("$('input').focus()")
    ui.key(page, "Enter")
    ui.key(page, "Enter", modifiers=4)
    ui.key(page, "Enter", modifiers=2)
    assert page.eval("intents") == ["steer", "queue", "queue"]
    page.eval("$('input').dispatchEvent(new KeyboardEvent('keydown', "
              "{key:'Enter',isComposing:true,bubbles:true,cancelable:true}))")
    ui.key(page, "Enter", modifiers=8)
    assert page.eval("intents.length") == 3
    assert "\n" in page.eval("$('input').value")
    page.eval("send = originalSend")


@pytest.mark.parametrize(("prefix", "newline"), [("", "\n"), ("1. ", "\n2. ")])
def test_shift_enter_keeps_the_last_line_of_a_wrapped_draft_in_view(page, prefix, newline):
    draft = prefix + "A paragraph that wraps across many lines. " * 100
    page.eval("input.focus()")
    page.call("Input.insertText", {"text": draft})
    page.eval("input.scrollTop = input.scrollHeight")
    assert page.eval("input.scrollTop > 0")
    ui.key(page, "Enter", modifiers=8)
    assert page.eval("input.value") == draft + newline
    assert page.eval("input.selectionStart === input.value.length")
    assert page.eval("input.scrollHeight - input.clientHeight - input.scrollTop") <= 1
    if prefix:
        ui.key(page, "Enter", modifiers=8)  # End the list without losing the blank line.
        assert page.eval("input.value") == draft + "\n"
        assert page.eval("input.scrollHeight - input.clientHeight - input.scrollTop") <= 1


def test_shift_enter_in_the_middle_of_a_long_list_keeps_the_edit_in_view(page):
    before, after = "- item\n" * 40 + "- split", " here\n" + "- item\n" * 40
    page.eval("input.focus()")
    page.call("Input.insertText", {"text": before + after})
    page.eval(f"input.setSelectionRange({len(before)}, {len(before)})")
    top = page.eval("input.scrollTop = Math.round((input.scrollHeight - input.clientHeight) / 2)")
    ui.key(page, "Enter", modifiers=8)
    assert page.eval("input.value") == before + "\n- " + after
    assert page.eval("input.selectionStart") == len(before) + 3
    assert abs(page.eval("input.scrollTop") - top) <= 1


def test_busy_composer_explains_both_intents_and_the_transport_fallback(page):
    page.eval("setState({busy:true,steer:true,project:null}); hint()")
    assert "Enter steers" in page.eval("$('hint').textContent")
    assert "Enter queues" in page.eval("$('hint').textContent")
    page.eval("setState({busy:true,steer:false,project:null}); hint()")
    assert "next step" in page.eval("$('hint').textContent")
    assert "Enter queues" in page.eval("$('hint').textContent")
    page.eval("setState(null)")


def test_new_conversation_uses_readme_lettering_and_a_large_logo_in_default_dark(page):
    assert page.eval("document.documentElement.dataset.theme") == "dark"
    page.eval("view.overview.ready = true; log.replaceChildren(welcome())")
    page.wait_for("log.querySelector('.welcome-tagline img').complete")
    assert page.eval("log.querySelector('.welcome-brand img.on-dark').getBoundingClientRect().width") >= 250
    assert page.eval("log.querySelector('.welcome-tagline img').naturalWidth") > 0
    assert "Your model. Your files." not in page.eval("log.textContent")
    # The asset contains exactly the README's outline, not a platform-dependent approximation of its font.
    box = page.eval("fetch('/welcome-tagline.svg').then(r=>r.text()).then(s=>{"
                    "const holder=document.createElement('div'); holder.innerHTML=s; document.body.append(holder);"
                    "const svg=holder.querySelector('svg'), b=svg.querySelector('path').getBBox();"
                    "const v=svg.viewBox.baseVal;"
                    "const fits=b.x>=v.x && b.y>=v.y && b.x+b.width<=v.x+v.width && b.y+b.height<=v.y+v.height;"
                    "const result={fits,x:b.x,y:b.y,width:b.width,height:b.height}; holder.remove(); return result;})")
    assert box["fits"], json.dumps(box)
    ui.review_screenshots(page, "welcome-composer")


def test_a_new_session_page_writes_its_logo_then_brings_in_the_lettering_and_leaves_the_still_page(page):
    # Frames are stepped by hand: the clock stands still until it is moved, and each frame runs at a chosen time.
    page.call("Emulation.setEmulatedMedia",
              {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
    page.eval("Object.defineProperty(navigator, 'webdriver', {get: () => false}); window.clock_ = 0;"
              "performance.now = () => clock_; window.frames_ = [];"
              "window.requestAnimationFrame = cb => frames_.push(cb)")
    step = "(t => { clock_ = t; const q = frames_; window.frames_ = []; q.forEach(f => f(t)); })"
    page.eval("view.overview.ready = true; log.replaceChildren(welcome())")
    page.wait_for("log.querySelectorAll('.welcome-motion').length === 2 && frames_.length > 0")
    # the page's own images are kept, hidden under the drawing
    assert page.eval("[...log.querySelectorAll('.welcome-brand img, .welcome-tagline img')]"
                     ".every(i => getComputedStyle(i).visibility === 'hidden')")
    assert page.eval("getComputedStyle(log.querySelector('.welcome-motion')).position") == "absolute"
    # the mark is written as the opening animation writes it: the film's outline growing along its pen stroke, the
    # lettering not yet there
    page.eval(f"{step}(600)")
    marks = "[...log.querySelectorAll('.welcome-brand .mark path')].map(p => p.getAttribute('d'))"
    film = page.eval("fetch('/splash.svg').then(r => r.text()).then(s => s.match(/ d=\"([^\"]+)\"/)[1])")
    growing = page.eval(marks)
    assert len(set(growing)) == 1 and "A" in growing[0] and growing[0] != film
    line = "log.querySelector('.welcome-tagline .welcome-motion > path')"
    assert page.eval(f"{line}.style.opacity") == "0"
    # drawn again while it plays (a project chosen, then loaded): the new page goes on from there, not blank again
    page.eval("log.replaceChildren(welcome())")
    page.wait_for("log.querySelectorAll('.welcome-motion').length === 2")
    assert page.eval(marks) == growing
    # written, the logo's own mark comes up over it while the logo steps aside: the drawing ends as the page's image
    still = page.eval("fetch('/logo-on-light.svg').then(r => r.text())"
                      ".then(s => s.match(/<path[^>]* d=\"([^\"]+)\"/)[1])")
    page.eval(f"{step}(1600)")
    assert page.eval(marks) == [film] * 10
    over = "log.querySelector('.welcome-brand .mark-still')"
    assert page.eval(f"[...{over}.querySelectorAll('path')].every(p => p.getAttribute('d') === {json.dumps(still)})")
    assert 0 < float(page.eval(f"{over}.style.opacity")) < 1
    # then the lettering comes in from the left behind a soft edge, as the name does
    page.eval(f"{step}(2500)")
    assert page.eval(f"{over}.style.opacity") == "1"
    assert page.eval(f"{line}.getAttribute('mask')").startswith("url(#")
    edge = "+log.querySelector('.welcome-tagline linearGradient[id$=wipe]').getAttribute('x2')"
    middle = page.eval(edge)
    view_box = page.eval("log.querySelector('.welcome-tagline .welcome-motion').viewBox.baseVal.x")
    assert view_box < middle < view_box + 550 and 0 < float(page.eval(f"{line}.style.opacity")) <= 1
    page.eval(f"{step}(3000)")
    assert page.eval(edge) > middle
    page.eval(f"{step}(3300)")
    assert page.eval("log.querySelectorAll('.welcome-motion, .writing').length") == 0
    assert page.eval("[...log.querySelectorAll('.welcome-tagline img')]"
                     ".every(i => getComputedStyle(i).visibility === 'visible')")
    # drawn again in place, after Settings changed, it stays still; so it does under the opening animation
    page.eval("log.replaceChildren(welcome(true))")
    page.eval("document.documentElement.classList.add('splashing'); log.append(welcome());"
              "document.documentElement.classList.remove('splashing')")
    page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
    page.eval("log.append(welcome())")
    assert page.eval("log.querySelectorAll('.welcome-motion, .writing').length") == 0
    assert not page.exceptions


def test_the_pen_reads_outlines_itself_as_the_browser_measures_them(page):
    # The welcome page works its pens out from the path data, not point by point from the browser, which froze the
    # page for most of a second before the drawing began; the points must lie on the same outline.
    result = page.eval("""Promise.all(['/splash.svg', '/welcome-tagline.svg'].map(u => fetch(u).then(r => r.text())))
      .then(([logo, hand]) => {
        const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
        document.body.append(svg);
        const outlines = [logo.match(/ d="([^"]+)"/)[1], ...hand.match(/ d="([^"]+)"/)[1].match(/M[^M]*/g)];
        const worst = Math.max(...outlines.map(d => {        // each point against the browser's at the same length
          const p = document.createElementNS(ns, 'path');
          p.setAttribute('d', d);
          svg.append(p);
          const pts = freehandOutline(d, .5), L = p.getTotalLength();
          return Math.max(...pts.map((q, i) => {
            const r = p.getPointAtLength(i * L / pts.length);
            return Math.hypot(r.x - q[0], r.y - q[1]);
          }));
        }));
        const start = performance.now();
        outlines.forEach(d => freehandOutline(d, .35));
        svg.remove();
        return {worst, ms: performance.now() - start, count: outlines.length};
      })""")
    assert result["count"] == 45 and result["worst"] < .5, result
    assert result["ms"] < 200, result


def test_a_steer_receipt_does_not_remove_an_earlier_queued_followup(page):
    page.eval("view.waiting = ['later', 'now'].map(text => {"
              "const n=el('div','note queued',text); n.dataset.text=text; log.append(n); return n;})")
    page.eval("showEvent({type:'user',text:'now',queued:true})")
    assert page.eval("view.waiting.map(n => n.dataset.text)") == ["later"]
    assert page.eval("view.waiting[0].isConnected")


def test_a_queued_note_survives_the_current_turn_and_is_removed_when_its_own_turn_starts(page):
    page.eval("const n=el('div','note queued','later'); n.dataset.text='later'; n.dataset.mode='queue';"
              "log.append(n); view.waiting=[n]")
    page.eval("showEvent({type:'turn_end',status:'replied'})")
    assert page.eval("view.waiting.length === 1 && view.waiting[0].isConnected")
    page.eval("showEvent({type:'user',text:'later',n:1})")
    assert page.eval("view.waiting.length") == 0


def test_failed_turn_returns_queued_text_and_images_to_the_composer(page):
    page.eval("showEvent({type:'returned',texts:['later'],images:[{name:'shot.png',data:'aGVsbG8='}]})")
    assert page.eval("$('input').value") == "later"
    assert page.eval("view.images[0].data") == "aGVsbG8="
    assert page.eval("document.querySelector('#thumbs img').src.startsWith('data:image/')")
    assert "back in the input" in page.eval("$('notice').textContent")


@pytest.mark.parametrize("busy", [False, True])
def test_old_backend_cannot_silently_turn_queue_into_steer(page, busy, tmp_path):
    session.set_trust(tmp_path, True)
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    page.eval("delete view.overview.message_modes; "
              f"setState({{...view.state,busy:{str(busy).lower()}}}); "
              "input.value='wait until the turn ends'; "
              "view.images=[{name:'shot.png',data:'aGVsbG8=',url:'data:image/png;base64,aGVsbG8='}]; "
              "view.files=[{name:'notes.txt',path:'/tmp/notes.txt'}]; drawThumbs(); "
              "window.sentRequests=[]; window.composerApi=api; "
              "api=async (path, body) => { if (!path.endsWith('/message')) return composerApi(path, body); "
              "sentRequests.push({path,body}); return {result:'queued'}; }")
    try:
        page.eval("send('queue').then(() => true)")
        assert page.eval("sentRequests") == []
        assert page.eval("input.value") == "wait until the turn ends"
        assert page.eval("view.images.length === 1 && view.files.length === 1 && !view.sending")
        assert "message has not been sent" in page.eval("$('notice').textContent")
        assert "restart the local service" in page.eval("$('notice').textContent")
    finally:
        page.eval("api=composerApi")


@pytest.mark.parametrize("mode,supported", [("steer", True), ("queue", True), ("steer", False)])
def test_composer_sends_explicit_intent_and_keeps_old_backend_steering(page, mode, supported, tmp_path):
    session.set_trust(tmp_path, True)
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    page.eval("setState({...view.state,busy:true}); "
              "input.value='follow up'; window.sentRequests=[]; window.composerApi=api; "
              "api=async (path, body) => { if (!path.endsWith('/message')) return composerApi(path, body); "
              "sentRequests.push({path,body}); showEvent({type:'queue_changed',state:{...view.state,"
              "queued_messages:[{id:'q1',text:body.text,mode:body.mode,images:[]}]}}); return {result:'queued'}; }")
    if not supported:
        page.eval("delete view.overview.message_modes")
    try:
        page.eval(f"send('{mode}').then(() => true)")
        assert page.eval("sentRequests.length") == 1
        assert page.eval("sentRequests[0].body.mode") == mode
        assert page.eval("input.value") == ""
        assert page.eval("view.waiting[0].dataset.mode") == mode
    finally:
        page.eval("api=composerApi")


def open_conversation(page, tmp_path, monkeypatch, *, busy=False):
    from freehand.control import Controller

    session.set_trust(tmp_path, True)
    controllers = []
    original = Controller.__init__

    def capture(self, *args, **kwargs):
        original(self, *args, **kwargs)
        controllers.append(self)

    monkeypatch.setattr(Controller, "__init__", capture)
    sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
    controller = controllers[-1]
    controller.agent.journal("user", text="Initial request")
    controller.agent.journal("assistant", text="Working on the initial request.")
    controller.mine()  # Fixture setup is not an external edit that should redraw the page during a click.
    controller.busy = busy
    page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
    return controller


@pytest.fixture()
def queued_session(page, tmp_path, monkeypatch):
    controller = open_conversation(page, tmp_path, monkeypatch, busy=True)
    try:
        yield controller
    finally:
        controller.busy = False


def say(controller, text):
    controller.observe("stream", {"event": "response.output_text.delta", "data": {"delta": text}})


def submit_command(page, text):
    page.eval("input.focus()")
    page.call("Input.insertText", {"text": text})
    ui.key(page, "Enter")


def test_model_commands_run_on_enter_and_report_errors_without_starting_a_session(page):
    page.eval("view.commands.push({name: 'models-local'})")
    for command in ("/model", "/models"):
        submit_command(page, command)
        page.wait_for("Boolean(document.querySelector('.pop.models'))")
        assert page.eval("input.value") == ""
        page.eval("closeMenus()")

    submit_command(page, "/model unlisted")
    assert page.eval("!input.value && !view.session && view.next.model === 'unlisted'")
    page.eval("chooseModel = name => { if (name === 'bad') throw new Error('Invalid model'); "
              "return Promise.reject(new Error('Not saved')); }")
    for command, error in [("/models bad", "Invalid model"), ("/model other", "Not saved")]:
        submit_command(page, command)
        page.wait_for(f"!$('notice').hidden && $('notice').textContent.includes('{error}')")
        assert page.eval("!input.value && !view.session && !view.sending")


@pytest.mark.parametrize("command", ["/model", "/models"])
def test_model_commands_refit_the_saved_effort(page, tmp_path, monkeypatch, isolated_home, command):
    session.save_setting("model", "wide")
    session.save_setting("reasoning_effort", "xhigh")
    efforts = {"api.openai.com": {"wide": "low high xhigh", "limited": "low high"}}
    (isolated_home / "models.json").write_text(json.dumps({"efforts": efforts}))
    controller = open_conversation(page, tmp_path, monkeypatch)
    assert controller.agent.cfg["reasoning_effort"] == session.load_settings()["reasoning_effort"] == "xhigh"
    submit_command(page, command + " limited")
    page.wait_for("view.state.model === 'limited' && effortNow() === 'high'")
    saved = session.load_settings()
    assert controller.agent.cfg["model"] == saved["model"] == "limited"
    assert controller.agent.cfg["reasoning_effort"] == saved["reasoning_effort"] == "high"


@pytest.mark.parametrize("command", ["/model", "/models"])
def test_model_commands_report_a_refused_switch_without_sending(page, tmp_path, monkeypatch, command):
    session.save_setting("model", "original")
    controller = open_conversation(page, tmp_path, monkeypatch)
    controller.agent.cfg["gateway"] = {"api_base": "https://gateway.example", "model_providers": {"bad": "unknown"}}
    before = session.load_settings()
    config = (controller.dir / "config.json").read_bytes()
    submit_command(page, command + " bad")
    page.wait_for("!$('notice').hidden && $('notice').textContent.includes('gateway.model_providers')")
    assert page.eval("!input.value && !view.sending && modelNow() === 'original'")
    assert page.eval("view.session") == controller.dir.name
    assert controller.agent.cfg["model"] == "original" and session.load_settings() == before
    assert (controller.dir / "config.json").read_bytes() == config
    assert list(session.sessions_dir().iterdir()) == [controller.dir]
    assert not page.eval("performance.getEntriesByType('resource').some(r => r.name.endsWith('/message'))")


@pytest.mark.parametrize("command", ["/model", "/models"])
def test_model_command_keeps_an_unlisted_name_pending_until_the_turn_ends(page, queued_session, command):
    before = queued_session.agent.cfg["model"]
    saved = session.load_settings()
    submit_command(page, command + "  custom  model ")
    page.wait_for("view.state.pending?.model === 'custom  model'")
    assert queued_session.agent.cfg["model"] == before and not queued_session.queued
    assert session.load_settings() == saved
    with queued_session.lock:
        queued_session._finish_work()
    page.wait_for("!view.state.busy && view.state.model === 'custom  model'")
    assert queued_session.agent.cfg["model"] == session.load_settings()["model"] == "custom  model"


def test_model_chip_distinguishes_pending_effort_from_the_current_turn(page, queued_session):
    effort = "document.querySelector('#model .effort').textContent"
    current = page.eval(effort)
    page.set_viewport(375, 812)
    page.eval("setEffort('xhigh')")
    assert page.eval(effort) == f"{current} → Extra high (next turn)"
    assert page.eval("effortNow()") == "xhigh"
    assert page.eval("$('model').scrollWidth <= $('model').clientWidth")
    assert page.eval("document.querySelector('#model .name').clientWidth > 0")

    with queued_session.lock:
        queued_session._finish_work()
    page.wait_for("!view.state.busy")
    assert page.eval(effort) == "Extra high"


def test_pending_effort_shows_the_level_the_new_model_will_use(page, queued_session, monkeypatch):
    monkeypatch.setattr("freehand.modelmetadata.bundled_efforts", lambda: {"api.openai.com": {"limited": "low high"}})
    effort = "document.querySelector('#model .effort').textContent"
    page.eval("setEffort('xhigh')")
    page.eval("chooseModel('limited')")
    assert page.eval(effort) == "High (next turn)"
    assert page.eval("effortNow()") == "high"

    with queued_session.lock:
        queued_session._finish_work()
    page.wait_for("!view.state.busy")
    assert page.eval(effort) == "High"


def test_reopening_a_conversation_shows_the_reply_from_its_start(page, queued_session):
    page.call("Emulation.setEmulatedMedia",
              {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
    controller = queued_session
    sid = json.dumps(controller.dir.name)
    controller.observe("model_call", {"turn": 1})
    say(controller, "One, ")
    page.eval("clearSession()")
    say(controller, "two, ")
    # more of it comes after the conversation was read and before the page listens
    page.eval("window.readApi = api; api = async (path, body) => { const data = await readApi(path, body); "
              "if (path.includes('?history=recent')) await new Promise(resolve => window.releaseRead = resolve); "
              f"return data; }}; void openSession({sid})")
    page.wait_for("typeof releaseRead === 'function'")
    buffered = "three, " * 300
    say(controller, buffered)
    page.eval("api = readApi; releaseRead()")
    page.wait_for(f"view.session === {sid} && view.stream?.readyState === 1")
    prefix = "One, two, " + buffered
    page.wait_for(f"view.text?.raw === {json.dumps(prefix)}")
    assert page.eval("view.text.shown === view.text.raw.length")
    say(controller, "four")
    shown = "[...document.querySelectorAll('#log .say')].map(n => n.textContent.trim()).slice(-1)[0]"
    reply = prefix + "four"
    page.wait_for(f"{shown} === {json.dumps(reply)}")
    # once it is in the conversation, reopening shows it once
    controller.agent.items.append({"role": "assistant", "content": reply})
    controller.agent.journal("assistant", text=reply)
    page.eval(f"clearSession(); openSession({sid}).then(() => true)")
    assert page.eval("[...document.querySelectorAll('#log .say')]"
                     ".filter(n => n.textContent.includes('One, two')).length") == 1


def test_first_connection_recovers_an_expired_replay_without_reconnecting(page, queued_session, monkeypatch):
    c = queued_session
    c.observe("model_call", {"turn": 1})
    say(c, "Start ")
    page.eval("clearSession(); window.readApi = api; window.readCount = 0; "
              "api = async (path, body) => { const data = await readApi(path, body); "
              "if (path.includes('?history=recent') && ++readCount === 1) "
              "await new Promise(resolve => window.releaseRead = resolve); return data; }; "
              f"void openSession({json.dumps(c.dir.name)})")
    page.wait_for("typeof releaseRead === 'function'")
    for _ in range(c.buffer.maxlen + 1):
        say(c, "x")
    read = c.opening_history

    def while_subscribed(recent):
        # Both deltas reach the listener, but only the first belongs to the new snapshot.
        say(c, " before")
        data = read(recent)
        say(c, " after")
        return data

    monkeypatch.setattr(c, "opening_history", while_subscribed)
    page.eval("releaseRead()")
    try:
        page.wait_for("view.stream?.readyState === 1 && view.text?.raw?.startsWith('Start ')")
        say(c, " end")
        page.wait_for("view.text.raw.endsWith(' end')")
        assert page.eval("view.text.raw") == "Start " + "x" * (c.buffer.maxlen + 1) + " before after end"
        assert page.eval("readCount") == 1
    finally:
        page.eval("api = readApi")


def queue_text(page, text):
    page.eval(f"input.value={json.dumps(text)}; send('queue').then(() => true)")
    page.wait_for("view.waiting.length > 0")


def hover(page, selector):
    x, y = page.eval(f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect(); "
                     "return [r.left + 10, r.top + r.height / 2]; })()")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})


SETTINGS = ("[...document.querySelectorAll('#outbox .queued')].map(n => ['.queue-model', '.queue-effort']"
            ".map(s => n.querySelector(s)).filter(e => e?.checkVisibility()).map(e => e.innerText.trim()))")


def test_a_row_names_model_and_effort_when_they_change_and_on_hover(page, queued_session):
    page.set_viewport(1000, 700)
    base = page.eval("modelLabel(view.state.model)")
    level = page.eval("effortName(view.state.reasoning_effort, view.state.efforts)")
    queued_session.send("Same settings", mode="queue")
    queued_session.configure("reasoning_effort", "low")
    queued_session.send("Another level", mode="queue")
    queued_session.configure("model", "gpt-6.3-astra")
    queued_session.send("Another model, same level", mode="queue")
    page.wait_for("view.waiting.length === 3")
    ui.click(page, ".queue-more")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
    page.eval("document.activeElement.blur()")
    assert page.eval(SETTINGS) == [[], ["Low"], ["GPT-6.3 Astra", "Low"]]
    hover(page, "#outbox .queued:nth-child(1) .queue-preview")
    assert page.eval(SETTINGS)[0] == [base, level]


@pytest.mark.parametrize("width", [390, 1000])
def test_a_long_queued_message_opens_across_the_row_and_can_be_folded_after_scrolling(page, queued_session, width):
    page.set_viewport(width, 700)
    queued_session.configure("model", "gpt-6.3-astra")
    queued_session.send("Look into the uploads. " * 12 + "\n\nMore detail.\n" * 40, mode="queue")
    queued_session.send("Then the README", mode="queue")
    page.wait_for("view.waiting.length === 2")
    assert page.eval("document.querySelector('#outbox .queue-preview').clientWidth") > 100
    assert page.eval("$('outbox').clientHeight") < 70
    ui.click(page, "#outbox summary")
    assert page.eval("$('outbox').clientHeight <= innerHeight * .3 + 1 && $('outbox').scrollHeight > 400")
    assert page.eval("$('outbox').scrollWidth <= $('outbox').clientWidth")
    assert page.eval("document.querySelector('#outbox .queue-settings').getBoundingClientRect().bottom"
                     " <= document.querySelector('#outbox summary').getBoundingClientRect().top + 1")
    assert page.eval("document.querySelector('#outbox .queue-body').clientWidth > $('outbox').clientWidth * .9")
    page.eval("$('outbox').scrollTop = 300")
    ui.click(page, "#outbox summary")
    assert not page.eval("document.querySelector('#outbox details').open")
    for i in range(12):
        queued_session.send(f"Follow-up {i}", mode="queue")
    page.wait_for("view.waiting.length === 14")
    ui.click(page, ".queue-more")
    page.eval("$('outbox').scrollTop = $('outbox').scrollHeight")
    ui.click(page, ".queue-more")
    assert page.eval("[...document.querySelectorAll('#outbox .queued')].filter(n => !n.hidden).length") == 1


def test_queued_effort_follows_the_message_across_reload_and_composer_changes(page, queued_session):
    page.eval("setEffort('medium')")
    queue_text(page, "same")
    queue_text(page, "same")
    queued_session.send("same", mode="steer")
    page.wait_for("view.waiting.length === 3")
    levels = "[...document.querySelectorAll('#outbox .queue-effort')].map(b => b.textContent)"
    assert page.eval(levels) == ["Medium", "Medium"]
    # Only the change from the running turn is named; the next message repeats it.
    assert page.eval("[...document.querySelectorAll('#outbox .queue-effort')].map(b => b.matches('.same'))") == [
        False, True]
    ui.click(page, ".queue-more")
    hover(page, "#outbox .queued:nth-child(3) .queue-preview")
    ui.click(page, "#outbox .queued:nth-child(3) .queue-effort")
    assert page.eval("document.querySelector('.pop [aria-checked=true]').textContent") == "medium"
    ui.click(page, ".pop button:first-of-type")
    page.wait_for(f"{levels}[1] === 'Low'")
    page.eval("setEffort('xhigh')")
    reload_session(page, queued_session.dir.name)
    page.wait_for("view.waiting.length === 3")
    assert page.eval(levels) == ["Medium", "Low"]
    assert page.eval("effortNow()") == "xhigh"
    ui.click(page, ".queue-more")
    ui.click(page, "#outbox .queued:nth-child(2) .link")
    page.wait_for("view.waiting.length === 2")
    assert page.eval(levels) == ["Low"]


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_queue_effort_arrow_follows_the_menu_and_a_second_click_closes_it(page, queued_session, motion):
    page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": motion}]})
    queue_text(page, "review")
    button = "#outbox .queue-effort"
    arrow = f"document.querySelector('{button} svg')"
    hover(page, "#outbox .queue-preview")
    ui.click(page, button)
    page.wait_for(f"new DOMMatrix(getComputedStyle({arrow}).transform).a === -1")
    assert page.eval(f"getComputedStyle({arrow}).transitionDuration === '0s'") == (motion == "reduce")
    ui.click(page, button + " svg")
    assert page.eval("!document.querySelector('.pop') && document.activeElement.matches('.queue-effort')")
    page.wait_for(f"getComputedStyle({arrow}).transform === 'none'")


def test_queue_effort_keyboard_preserves_expanded_text_and_closes_on_withdrawal(page, queued_session):
    page.set_viewport(375, 750)
    queue_text(page, "修复 🐛 " * 80)
    ui.click(page, "#outbox summary")
    page.eval("document.querySelector('#outbox .queue-effort').focus()")
    ui.key(page, "Enter")
    page.wait_for("document.activeElement.matches('.pop')")
    ui.key(page, "Home")
    ui.key(page, "Enter")
    page.wait_for("document.querySelector('#outbox .queue-effort').textContent === 'Low'")
    assert page.eval("document.activeElement.matches('.queue-effort') && !!$('outbox').querySelector('details[open]')")
    assert page.eval("$('outbox').scrollWidth <= $('outbox').clientWidth")
    ui.key(page, "Enter")
    page.wait_for("document.activeElement.matches('.pop')")
    queued_session.unqueue("", queued_session.waiting[0]["id"])
    page.wait_for("$('outbox').hidden && !document.querySelector('.pop')")
    assert page.eval("document.activeElement === input")


def test_queue_effort_tracks_the_model_and_closes_when_its_row_scrolls_away(page, queued_session, monkeypatch):
    monkeypatch.setattr("freehand.modelmetadata.bundled_efforts",
                        lambda: {"api.openai.com": {"limited": "low high", "fixed": ""}})
    page.set_viewport(390, 600)
    page.eval("applyTheme('light'); setEffort('xhigh')")
    for i in range(12):
        queued_session.send(f"Question {i}", mode="queue")
    page.wait_for("view.waiting.length === 12")
    ui.click(page, ".queue-more")
    hover(page, "#outbox .queue-preview")
    ui.click(page, "#outbox .queue-effort")
    page.wait_for("document.activeElement.matches('.pop')")
    page.eval("$('outbox').scrollTop = $('outbox').scrollHeight")
    page.wait_for("$('outbox').scrollTop > 0 && !document.querySelector('.pop')")
    page.eval("chooseModel('limited')")
    queued_session.send("On the other model", mode="queue")
    page.wait_for("view.waiting.length === 13")
    assert page.eval("document.querySelector('#outbox .queue-effort').textContent") == "Extra high"
    assert page.eval("[...document.querySelectorAll('.queue-model:not(.same)')].map(n => n.title)") == ["limited"]
    assert page.eval("Boolean(document.querySelector('#outbox .queued:last-child .queue-model'))")
    page.eval("document.querySelector('#outbox .queued:last-child details').open = true; "
              "$('outbox').scrollTop = $('outbox').scrollHeight")
    ui.click(page, "#outbox .queued:last-child .queue-effort")
    assert page.eval("[...document.querySelectorAll('.pop button')].map(b => b.textContent)") == ["low", "high"]
    page.set_viewport(900, 700)
    page.wait_for("!document.querySelector('.pop')")
    page.eval("chooseModel('fixed')")
    queued_session.send("No effort to choose", mode="queue")
    page.wait_for("view.waiting.length === 14")
    assert page.eval("!document.querySelector('#outbox .queued:last-child .queue-effort')")


def test_rejected_effort_edit_keeps_the_queued_image_and_draft(page, queued_session, monkeypatch):
    from freehand.control import ControlError

    def reject(queue_id, effort):
        raise ControlError("Cannot change this message.")

    monkeypatch.setattr(queued_session, "set_queue_effort", reject)
    page.eval("setEffort('medium')")
    queued_session.send("", [("shot.png", b"\x89PNG\r\n\x1a\nimage")], mode="queue")
    page.wait_for("!!document.querySelector('#outbox .queue-effort')")
    page.eval("input.value = 'new draft'")
    ui.click(page, "#outbox .queue-effort")
    ui.click(page, ".pop button:first-of-type")
    page.wait_for("$('notice').textContent.includes('Cannot change this message.')")
    assert page.eval("document.querySelector('#outbox .queue-effort').textContent") == "Medium"
    assert page.eval("input.value === 'new draft' && !!document.querySelector('#outbox img')")
    assert queued_session.waiting[0]["reasoning_effort"] == "medium"
def test_outbox_previews_the_next_delivery_and_preserves_expanded_rows(page, queued_session):
    controller = queued_session
    for text, mode in [("later", "queue"), ("next", "steer"), ("last", "queue")]:
        controller.send(text, mode=mode)
    page.wait_for("view.waiting.length === 3")
    visible = "[...$('outbox').children].filter(n => n.checkVisibility()).map(n => n.dataset.text)"
    toggle = "document.querySelector('#outbox .queue-more')"
    assert page.eval(visible) == ["next"]
    assert page.eval(f"{toggle}.innerText") == "2 more"
    assert page.eval(f"{toggle}.getAttribute('aria-expanded')") == "false"
    page.set_viewport(320, 680)
    assert page.eval("$('outbox').scrollWidth <= $('outbox').clientWidth")
    page.eval(f"{toggle}.focus()")
    ui.key(page, "Enter")
    assert page.eval(visible) == ["next", "later", "last"]
    assert page.eval(f"{toggle}.getAttribute('aria-expanded')") == "true"
    ui.click(page, "#outbox .queued:nth-child(2) summary")
    page.eval("setState({...view.state})")
    assert page.eval("document.activeElement === $('outbox').children[1].querySelector('summary')")
    assert page.eval("$('outbox').children[1].querySelector('details').open")
    ui.click(page, "#outbox .queue-more")
    assert page.eval(visible) == ["next"]
    controller.agent.take_pending()
    controller.observe("delivered", {"text": "next"})
    page.wait_for("view.waiting.length === 2")
    assert page.eval(visible) == ["later"]
    assert page.eval(f"{toggle}.innerText") == "1 more"
    ui.click(page, "#outbox .queue-more")
    ui.click(page, "#outbox .queued:last-child .link")
    page.wait_for("view.waiting.length === 1 && input.value === 'last'")
    assert page.eval(visible) == ["later"]
    assert not page.eval(f"Boolean({toggle})")
    controller.send("another", mode="queue")
    page.wait_for("view.waiting.length === 2")
    assert page.eval(visible) == ["later"]


def test_outbox_translates_controls_but_not_queued_text(page, queued_session):
    queued_session.send("Show less", mode="queue")
    queued_session.send("Up next", mode="queue")
    page.wait_for("view.waiting.length === 2")
    page.eval("freehandLanguage('ru')")
    assert page.eval("document.querySelector('#outbox .queue-more').innerText") == "Ещё 1"
    assert page.eval("document.querySelector('#outbox .queue-preview').innerText") == "Show less"
    page.eval("freehandLanguage('zh')")
    assert page.eval("document.querySelector('#outbox .queue-more').innerText") == "还有 1 条"
    assert page.eval("document.querySelector('#outbox .queue-preview').innerText") == "Show less"
    ui.click(page, "#outbox .queue-more")
    page.wait_for("document.querySelector('#outbox .queue-more').innerText === '收起'")
    ui.click(page, "#outbox .queued:last-child summary")
    assert page.eval("document.querySelector('#outbox .queued:last-child .queue-body').innerText") == "Up next"


def test_pending_message_stays_below_streaming_work_and_expands_full_text(page, queued_session):
    text = "A further question:\n\nSecond paragraph, including <script>literal text</script>.\nLast line."
    queue_text(page, text)
    page.eval("window.originalWaiting=view.waiting[0]; "
              "show({type:'assistant',text:'Another progress message'}); "
              "show({type:'tool_start',name:'bash',args:{command:'echo hi'}}); "
              "show({type:'tool_end',name:'bash',output:'hi',ok:true}); "
              "show({type:'assistant',text:'More progress'}); "
              "show({type:'turn_end',status:'replied',summary:''})")
    assert page.eval("view.waiting[0] === originalWaiting && !log.contains(originalWaiting)")
    assert page.eval("$('outbox').contains(originalWaiting) && !$('outbox').hidden")
    assert page.eval("$('outbox').getBoundingClientRect().bottom <= $('composer').getBoundingClientRect().top")
    assert page.eval("!originalWaiting.querySelector('details').open")
    assert page.eval("getComputedStyle($('outbox')).borderTopWidth") == "0px"
    assert page.eval("getComputedStyle($('outbox')).backgroundColor") == "rgba(0, 0, 0, 0)"
    assert page.eval("originalWaiting.querySelector('.queue-lead').innerText") == "Up next"
    assert page.eval("originalWaiting.querySelector('.link').getAttribute('aria-label')") == "Take back"
    assert page.eval("originalWaiting.querySelector('.queue-preview').checkVisibility()")
    # Keep the preview and take-back arrow centered on the same line.
    middles = page.eval("[originalWaiting.querySelector('.queue-preview'), originalWaiting.querySelector('.link'),"
                        " originalWaiting.querySelector('summary')]"
                        ".map(n => { const r = n.getBoundingClientRect(); return r.top + r.height / 2; })")
    assert max(middles) - min(middles) <= 1
    ui.click(page, "#outbox summary")
    assert page.eval("!originalWaiting.querySelector('.queue-preview').checkVisibility()")
    assert page.eval("originalWaiting.querySelector('details').open")
    assert page.eval("originalWaiting.querySelector('.queue-body').textContent") == text
    assert page.eval("!originalWaiting.querySelector('script')")
    page.eval("originalWaiting.querySelector('summary').focus(); setState({...view.state})")
    assert page.eval("document.activeElement === originalWaiting.querySelector('summary')")
    assert page.eval("originalWaiting.querySelector('details').open")
    ui.review_screenshots(page, "queue-expanded")
    page.set_viewport(390, 844)
    assert page.eval("$('outbox').scrollWidth <= $('outbox').clientWidth")
    assert page.eval("originalWaiting.querySelector('.queue-body').getBoundingClientRect().height > 0")
    ui.review_screenshots(page, "queue-mobile")
    ui.click(page, "#outbox summary")
    assert page.eval("!originalWaiting.querySelector('details').open")
    assert page.eval("originalWaiting.querySelector('.queue-preview').checkVisibility()")
    assert page.eval("!originalWaiting.querySelector('.queue-body').checkVisibility()")


@pytest.mark.parametrize("remote, local", [("edited", None), ("", None), ("edited", "typing here")])
def test_reopening_a_chat_picks_up_another_tabs_draft_without_replacing_input(page, remote, local):
    first, second = timeline.long_session(1), timeline.long_session(2)
    page.eval(f"openSession('{first}').then(() => true)")
    assert page.eval("setInput('initial'); grow(); saveDrafts(); freehandStorage.flush()")
    page.call("Runtime.evaluate", {"expression": f"window.other = open('/#{first}'); void 0", "userGesture": True})
    page.wait_for("other.document.querySelector('#input')?.value === 'initial'")
    if local:
        page.eval(f"setInput({json.dumps(local)}); grow(); clearTimeout(draftTimer)")
    assert page.eval(f"other.setInput({json.dumps(remote)}); other.grow(); other.saveDrafts(); "
                     "other.freehandStorage.flush()")
    page.wait_for(f"(JSON.parse(localStorage.getItem('freehand.drafts'))['{first}'] || '') === {json.dumps(remote)}")
    assert page.eval("input.value") == (local or "initial")
    page.eval("other.close()")
    page.eval(f"openSession('{second}').then(() => true)")
    page.eval(f"openSession('{first}').then(() => true)")
    assert page.eval("input.value") == (local or remote)
    assert page.eval("saveDrafts(); freehandStorage.flush()")
    assert json.loads(workbench_state.read()["freehand.drafts"]).get(first, "") == (local or remote)


@pytest.mark.parametrize("change", ["replace", "remove", "attachments-only"])
def test_reopening_a_chat_picks_up_the_other_tabs_files_and_images_with_its_text(page, change):
    first, second = timeline.long_session(1), timeline.long_session(2)
    page.eval(f"openSession('{first}').then(() => true)")

    def attach_pair(tab, name):
        page.eval(f"document.createElement('canvas').toBlob(blob => {tab}.attach(["
                  f"new File(['{name} contents'], '{name}.txt', {{type:'text/plain'}}), "
                  f"new File([blob], '{name}.png', {{type:'image/png'}})]))")
        page.wait_for(f"{tab}.document.querySelector('#thumbs .file')?.textContent.includes('{name}.txt') && "
                      f"{tab}.document.querySelector('#thumbs img')?.alt === '{name}.png'")

    def composer():
        return page.eval("[input.value, view.files.map(f => [f.name, f.text]), view.images.map(i => i.name)]")

    page.eval("setInput('old'); grow()")
    attach_pair("window", "old")
    assert page.eval("saveDrafts(); freehandStorage.flush()")
    page.call("Runtime.evaluate", {"expression": f"window.other = open('/#{first}'); void 0", "userGesture": True})
    page.wait_for("other.document.querySelector('#input')?.value === 'old' && "
                  "other.document.querySelector('#thumbs img')?.alt === 'old.png'")
    page.eval("other.document.querySelector('#thumbs .file button').click(); "
              "other.document.querySelector('#thumbs .image-remove').click()")
    if change != "attachments-only":
        page.eval("other.setInput('new'); other.grow()")
    if change != "remove":
        attach_pair("other", "new")
    assert page.eval("other.saveDrafts(); other.freehandStorage.flush()")
    for key, name in [("draftFiles", "new.txt"), ("draftImages", "new.png")]:
        expected = "undefined" if change == "remove" else json.dumps(name)
        page.wait_for(f"JSON.parse(localStorage.getItem('freehand.{key}'))['{first}']?.[0]?.name === {expected}")
    assert composer() == ["old", [["old.txt", "old contents"]], ["old.png"]]
    page.eval("other.close()")
    page.eval(f"openSession('{second}').then(() => true)")
    page.eval(f"openSession('{first}').then(() => true)")
    text = "old" if change == "attachments-only" else "new"
    assert composer() == ([text, [], []] if change == "remove" else [text, [["new.txt", "new contents"]], ["new.png"]])


def test_switching_conversations_and_reloading_restores_authoritative_queue(page, queued_session):
    controller = queued_session
    text = "Keep waiting\nThis full message must survive navigation."
    queue_text(page, text)
    queue_id = page.eval("view.waiting[0].dataset.id")
    sid = controller.dir.name
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    assert page.eval("$('outbox').hidden && view.waiting.length === 0")
    page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
    assert page.eval("view.waiting.map(n => n.dataset.id)") == [queue_id]
    assert page.eval("view.waiting[0].dataset.text") == text
    assert controller.state()["queued_messages"][0]["id"] == queue_id
    page.navigate(page.eval("location.href"))
    page.wait_for("view.waiting.length === 1")
    assert page.eval("view.waiting[0].dataset.id") == queue_id
    ui.click(page, "#outbox summary")
    assert page.eval("document.querySelector('#outbox .queue-body').textContent") == text


@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("newer", ["", "newer draft", "file", "image", "reading"])
def test_a_failed_shell_command_returns_only_to_its_own_chat(page, tmp_path, switch, newer):
    session.set_trust(tmp_path, True)
    first, other = [page.eval("api('/api/sessions', {}).then(made => made.id)") for _ in range(2)]
    page.eval(f"openSession('{first}').then(() => true)")
    page.eval("window.originalApi = api; api = (path, body) => path.endsWith('/shell') "
              "? new Promise((resolve, reject) => window.failShell = reject) : originalApi(path, body)")
    page.eval("setInput('!!echo fixture'); grow(); window.sent = send(); void 0")
    page.wait_for("Boolean(window.failShell) && !input.value")
    if newer == "image":
        page.eval("document.createElement('canvas').toBlob(blob => "
                  "attach([new File([blob], 'shot.png', {type:'image/png'})]))")
        page.wait_for("view.images.length === 1")
    elif newer in ("file", "reading"):
        page.eval("const file = new File(['notes'], 'doc.txt', {type:'text/plain'}); "
                  "file.text = () => new Promise(resolve => window.finishRead = resolve); attach([file])")
        if newer == "file":
            page.eval("finishRead('notes')")
            page.wait_for("view.files.length === 1")
    elif newer:
        page.eval(f"setInput('{newer}'); grow()")
    if switch:
        page.eval(f"openSession('{other}').then(() => true)")
    page.eval("failShell(Error('Not started')); sent.then(() => true)")
    if newer == "reading":
        page.eval("finishRead('notes')")
        page.wait_for("!attachmentReads.length")
    expected = {"": "!!echo fixture", "newer draft": "newer draft"}.get(newer, "")
    assert page.eval("saveDrafts(); freehandStorage.flush()")
    saved = json.loads(workbench_state.read().get("freehand.drafts", "{}"))
    assert saved.get(first, "") == expected and other not in saved
    if switch:
        assert page.eval("[input.value, view.files.length, view.images.length]") == ["", 0, 0]
        page.eval(f"openSession('{first}').then(() => true)")
    assert page.eval("input.value") == expected
    assert page.eval("view.files.map(f => f.name)") == (["doc.txt"] if newer in ("file", "reading") else [])
    assert page.eval("view.images.map(i => i.name)") == (["shot.png"] if newer == "image" else [])


def reload_session(page, sid):
    start = page.eval("performance.timeOrigin")
    page.call("Page.reload")
    page.wait_for(f"performance.timeOrigin !== {start} && typeof view !== 'undefined' && "
                  f"view.session === '{sid}' && view.stream?.readyState === 1")


@pytest.mark.parametrize("reload_away", [False, True], ids=["switch", "reload-other-chat"])
def test_failed_followup_returns_to_its_own_draft_after_switch(page, queued_session, monkeypatch, reload_away):
    controller = queued_session
    monkeypatch.setattr(controller, "turn", lambda text, images: False)
    sid = controller.dir.name
    png = page.eval("document.createElement('canvas').toDataURL().split(',')[1]")
    page.eval(f"view.images = [{{name:'shot.png',data:'{png}',url:'data:image/png;base64,{png}'}}]")
    queue_text(page, "first")
    queue_text(page, "second")
    page.eval("setInput('newer draft'); grow()")
    other = page.eval("api('/api/sessions', {}).then(made => made.id)")
    page.eval(f"openSession('{other}').then(() => true)")
    page.eval("setInput('unrelated'); grow(); saveDrafts()")
    assert page.eval("freehandStorage.flush()")
    controller.work("initial request", [])
    if reload_away:
        reload_session(page, other)
    assert page.eval("input.value") == "unrelated"
    assert page.eval("view.images.length") == 0
    page.eval(f"openSession('{sid}').then(() => true)")
    expected = "first\n\nsecond\n\nnewer draft"
    assert page.eval("input.value") == expected
    assert page.eval("view.images.map(i => [i.name, i.data])") == [["shot.png", png]]
    assert page.eval("!view.waiting.length && $('outbox').hidden")
    assert page.eval("freehandStorage.flush()")
    reload_session(page, sid)
    assert page.eval("input.value") == expected
    assert page.eval("view.images.map(i => i.name)") == ["shot.png"]


def test_reopening_before_a_returned_draft_syncs_does_not_duplicate_it(page, queued_session, monkeypatch):
    controller = queued_session
    monkeypatch.setattr(controller, "turn", lambda text, images: False)
    sid = controller.dir.name
    queue_text(page, "later")
    page.eval("window.realFetch = fetch; fetch = (path, opts) => path === '/api/workbench/state' "
              "? Promise.reject(new TypeError('Offline')) : realFetch(path, opts)")
    controller.work("initial request", [])
    page.wait_for("input.value === 'later' && freehandStorage.error")
    page.eval("clearSession()")
    page.eval(f"openSession('{sid}').then(() => true)")
    assert page.eval("input.value") == "later"
    page.eval("fetch = realFetch; setInput('edited'); grow(); saveDrafts()")
    assert page.eval("freehandStorage.flush()")
    reload_session(page, sid)
    assert page.eval("input.value") == "edited"


def test_other_tab_restores_return_once_before_first_save_completes(page, queued_session, monkeypatch):
    controller = queued_session
    monkeypatch.setattr(controller, "turn", lambda text, images: False)
    sid = controller.dir.name
    other = page.eval("api('/api/sessions', {}).then(made => made.id)")
    page.call("Runtime.evaluate", {"expression": f"window.other = open('/#{other}'); void 0", "userGesture": True})
    page.wait_for("other.document.readyState === 'complete' && Boolean(other.freehandStorage) && "
                  f"other.localStorage.getItem('freehand.lastSession') === {json.dumps(json.dumps(other))}")
    png = page.eval("document.createElement('canvas').toDataURL().split(',')[1]")
    page.eval(f"view.images = [{{name:'shot.png',data:'{png}',url:'data:image/png;base64,{png}'}}]")
    queue_text(page, "follow up")
    page.eval("setInput('follow up'); grow(); saveDrafts()")
    assert page.eval("freehandStorage.flush()")
    page.eval("window.realFetch = fetch; fetch = (path, opts) => path === '/api/workbench/state' "
              "? new Promise(resolve => { window.resumeSave = () => resolve(realFetch(path, opts)); }) "
              ": realFetch(path, opts)")
    controller.work("initial request", [])
    expected = json.dumps("follow up\n\nfollow up")
    page.wait_for(f"input.value === {expected} && !!window.resumeSave")
    page.wait_for(f"JSON.parse(other.localStorage.getItem('freehand.drafts') || '{{}}')['{sid}'] === {expected}")
    page.eval(f"other.openSession('{sid}').then(() => true)")
    assert page.eval("other.freehandStorage.flush()")
    assert page.eval(f"other.document.querySelector('#input').value === {expected}")
    assert page.eval("other.document.querySelectorAll('#thumbs img').length") == 1
    # The first tab may close without ever completing its save. The second receipt must stand alone.
    saved = workbench_state.read()
    assert json.loads(saved["freehand.drafts"])[sid] == json.loads(expected)
    assert [im["name"] for im in json.loads(saved["freehand.draftImages"])[sid]] == ["shot.png"]
    assert not controller.pending_returns
    page.eval("other.close(); fetch = realFetch; resumeSave(); true")
    assert page.eval("freehandStorage.flush()")
    reload_session(page, sid)
    assert page.eval(f"input.value === {expected}")
    assert page.eval("view.images.map(i => i.name)") == ["shot.png"]


def test_reload_after_failed_draft_save_preserves_identical_text_once_each(page, queued_session, monkeypatch):
    controller = queued_session
    monkeypatch.setattr(controller, "turn", lambda text, images: False)
    sid = controller.dir.name
    queue_text(page, "same")
    assert page.eval("freehandStorage.flush()")
    page.eval("window.realFetch = fetch; fetch = (path, opts) => path === '/api/workbench/state' "
              "? Promise.reject(new TypeError('Offline')) : realFetch(path, opts)")
    page.eval("setInput('same'); grow()")
    controller.work("initial request", [])
    expected = "same\n\nsame"
    page.wait_for(f"input.value === {json.dumps(expected)} && freehandStorage.error")
    reload_session(page, sid)
    assert page.eval("input.value") == expected


def test_restored_queue_can_take_back_exact_duplicate_with_files_and_images(page, queued_session, tmp_path):
    controller = queued_session
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    file = tmp_path / "notes.txt"
    file.write_text("Notes")
    page.eval(f"view.files=[{{name:'notes.txt',path:{json.dumps(str(file))}}}]; "
              f"view.images=[{{name:'shot.png',data:'{png}',url:'data:image/png;base64,{png}'}}]")
    queue_text(page, "identical")
    first = controller.state()["queued_messages"][0]
    controller.send(first["text"], mode="queue")
    page.wait_for("view.waiting.length === 2")
    second_id = controller.state()["queued_messages"][1]["id"]
    page.eval("clearSession()")
    page.eval(f"openSession({json.dumps(controller.dir.name)}).then(() => true)")
    assert page.eval("view.waiting.length") == 2
    page.eval("input.value='Draft already here'")
    ui.click(page, "#outbox .queued:first-child .link")
    page.wait_for("view.waiting.length === 1 && view.images.length === 1")
    assert page.eval("view.waiting[0].dataset.id") == second_id
    assert page.eval("input.value") == "identical\n\nDraft already here"
    assert page.eval("view.files.map(f => f.path)") == [str(file)]
    assert page.eval("view.images[0].name") == "shot.png"
    assert page.eval("view.images[0].data") == png
    assert not (controller.dir / "images").exists()
    assert controller.state()["queued_messages"][0]["id"] == second_id
    assert len(controller.deferred) == 1


def test_failed_turn_restores_steer_and_image_before_a_newer_draft(page, queued_session, monkeypatch):
    controller = queued_session
    monkeypatch.setattr(controller, "turn", lambda text, images: False)
    png = page.eval("document.createElement('canvas').toDataURL().split(',')[1]")
    page.eval(f"view.images = [{{name:'shot.png',data:'{png}',url:'data:image/png;base64,{png}'}}]; "
              "input.value='correction'; send('steer').then(() => true)")
    page.wait_for("view.waiting.length === 1")
    page.eval("setInput('new draft'); grow()")
    controller.work("initial request", [])
    page.wait_for("!view.state.busy && !view.waiting.length")
    assert page.eval("input.value") == "correction\n\nnew draft"
    assert page.eval("view.images.map(i => [i.name, i.data])") == [["shot.png", png]]
    page.wait_for("JSON.parse(localStorage.getItem('freehand.draftImages') || '{}')[view.session]?.length === 1")
    assert page.eval("freehandStorage.flush()")
    page.navigate(page.eval("location.href"))
    page.wait_for(f"view.session === '{controller.dir.name}' && view.stream?.readyState === 1")
    assert page.eval("input.value") == "correction\n\nnew draft"
    assert page.eval("view.images.map(i => [i.name, i.data])") == [["shot.png", png]]


def test_delivery_does_not_remove_identical_deferred_followup_or_resurrect_it(page, queued_session):
    controller = queued_session
    queue_text(page, "same")
    deferred_id = controller.state()["queued_messages"][0]["id"]
    controller.send("same", mode="steer")
    page.wait_for("view.waiting.length === 2")
    controller.agent.take_pending()
    controller.observe("delivered", {"text": "same"})
    page.wait_for("view.waiting.length === 1")
    assert page.eval("view.waiting[0].dataset.id") == deferred_id
    with controller.lock:
        controller.deferred.pop(0)
        controller.forget_waiting("same", "queue")
        controller.emit({"type": "user", "text": "same", "queue_id": deferred_id, "n": 1})
    page.wait_for("view.waiting.length === 0")
    page.eval("setState({...view.state,busy:true})")
    assert page.eval("$('outbox').hidden && view.waiting.length === 0")


def test_late_send_acknowledgement_cannot_recreate_delivered_queue_card(page, queued_session):
    controller = queued_session
    page.eval("window.originalQueueApi=api; api=async (path, body) => { "
              "const result=await originalQueueApi(path, body); "
              "if (path.endsWith('/message')) await new Promise(resolve => window.releaseQueueAck=resolve); "
              "return result; }; input.value='quick follow-up'; void send('queue')")
    try:
        page.wait_for("view.waiting.length === 1 && typeof releaseQueueAck === 'function'")
        entry = controller.state()["queued_messages"][0]
        with controller.lock:
            controller.deferred.pop(0)
            controller.forget_waiting(entry["text"], "queue")
            controller.emit({"type": "user", "text": entry["text"], "queue_id": entry["id"], "n": 1})
        page.wait_for("view.waiting.length === 0")
        page.eval("releaseQueueAck()")
        page.wait_for("!view.sending")
        assert page.eval("$('outbox').hidden && view.waiting.length === 0")
    finally:
        page.eval("api=originalQueueApi")


def test_withdrawal_during_navigation_restores_the_original_conversation_draft(page, queued_session):
    controller = queued_session
    queue_text(page, "Return to the right conversation")
    page.eval("window.originalWithdrawalApi=api; api=async (path, body) => { "
              "const result=await originalWithdrawalApi(path, body); "
              "if (path.endsWith('/unqueue')) await new Promise(resolve => window.releaseWithdrawal=resolve); "
              "return result; }")
    try:
        ui.click(page, "#outbox .link")
        page.wait_for("typeof releaseWithdrawal === 'function'")
        page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
        page.eval("input.value='Other conversation draft'; releaseWithdrawal()")
        page.wait_for(f"drafts[{json.dumps(controller.dir.name)}] === 'Return to the right conversation'")
        assert page.eval("input.value") == "Other conversation draft"
        page.eval(f"openSession({json.dumps(controller.dir.name)}).then(() => true)")
        assert page.eval("input.value") == "Return to the right conversation"
        assert page.eval("$('outbox').hidden")
        assert not controller.deferred
    finally:
        page.eval("api=originalWithdrawalApi")


@pytest.mark.parametrize("literal, switch", [(" /new", False), (" /model", False), (" /new", True)])
@pytest.mark.parametrize("recall", [False, True], ids=["direct", "history"])
def test_failed_literal_slash_message_retries_as_text(page, literal, switch, recall):
    # Session messages come before browser history, where the failed attempt is stored.
    first = timeline.long_session(0 if recall else 1)
    other = timeline.long_session(2) if switch else None
    page.eval(f"openSession('{first}').then(() => true)")
    page.eval("window.originalApi = api; window.requests = []; api = async (path, body) => { "
              "if (!path.endsWith('/message')) return originalApi(path, body); requests.push(body.text); "
              "if (requests.length === 1) await new Promise((ok, fail) => window.rejectSend = fail); "
              "return {result:'sent'}; }")
    page.eval(f"setInput({json.dumps(literal)}); grow(); input.focus()")
    ui.key(page, "Enter")
    page.wait_for("Boolean(window.rejectSend)")
    if switch:
        page.eval(f"openSession('{other}').then(() => true)")
    page.eval("rejectSend(Error('Not sent'))")
    page.wait_for("!view.sending")
    if switch:
        assert page.eval("input.value") == ""
        page.eval(f"openSession('{first}').then(() => true)")
    assert page.eval("input.value") == literal
    page.eval("input.focus()")
    if recall:
        page.eval("input.setSelectionRange(0, 0)")
        ui.key(page, "ArrowUp")
        assert page.eval("backlog.at") == 0
        assert page.eval("input.value") == literal
    ui.key(page, "Enter")
    page.wait_for("requests.length === 2")
    assert page.eval("requests") == [literal.strip()] * 2
    assert page.eval("view.session") == first


def test_a_message_sent_with_outer_spaces_appears_once_in_the_input_history(page):
    page.eval(f"openSession('{timeline.long_session(1)}').then(() => true)")
    page.eval("window.originalApi = api; api = async (path, body) => path.endsWith('/message') "
              "? {result: 'sent'} : originalApi(path, body)")
    page.eval("setInput(' hello '); grow(); input.focus()")
    ui.key(page, "Enter")
    page.wait_for("!view.sending && input.value === ''")
    page.eval("view.sent.push('hello')")                # as the service echoes it
    assert page.eval("(() => { const browse = {list: []}; appendSent(browse, view.sent); "
                     "return browse.list.filter(t => t.trim() === 'hello'); })()") == ["hello"]


@pytest.mark.parametrize("switch", [False, True], ids=["same-chat", "other-chat"])
@pytest.mark.parametrize("message", ["Failed message", ""], ids=["with-text", "attachments-only"])
def test_failed_send_restores_attachments_before_newer_draft_even_after_reload(page, switch, message):
    first = timeline.long_session(1)
    second = timeline.long_session(2) if switch else None

    def draft(text, name):
        page.eval(f"input.value = {json.dumps(text)}; "
                  f"view.files = [{{name:'{name}.txt', text:'{name} contents'}}]; "
                  f"view.images = [{{name:'{name}.png', data:pixel, url:'data:image/png;base64,' + pixel}}]; "
                  "drawThumbs(); grow()")

    def check(text, names):
        assert page.eval("input.value") == text
        assert page.eval("view.files.map(f => [f.name, f.text])") == [[f"{n}.txt", f"{n} contents"] for n in names]
        assert page.eval("view.images.map(i => i.name)") == [f"{n}.png" for n in names]

    page.eval("const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1; "
              "window.pixel = canvas.toDataURL().split(',')[1]")
    if switch:
        page.eval(f'openSession("{second}")')
        draft("Other conversation draft", "other")
    page.eval(f'openSession("{first}")')
    draft(message, "failed")
    page.eval("window.originalSendApi = api; "
              "api = (path, body) => path.endsWith('/message') "
              "? new Promise((resolve, reject) => window.rejectSend = reject) "
              ": originalSendApi(path, body); void send()")
    try:
        page.wait_for("typeof rejectSend === 'function'")
        check("", [])
        draft("New unsent draft", "new")
        if switch:
            page.eval(f'openSession("{second}")')
            check("Other conversation draft", ["other"])
        page.eval("rejectSend(new Error('Offline test'))")
        page.wait_for("!view.sending")
    finally:
        page.eval("api = originalSendApi")

    expected = (message + "\n\n" if message else "") + "New unsent draft"
    if switch:
        check("Other conversation draft", ["other"])
    else:
        check(expected, ["failed", "new"])
    # Do not switch back before reload: opening the original draft would save it again and mask a missing write.
    saved = f"JSON.parse(localStorage.getItem('freehand.draftFiles') || '{{}}')['{first}']"
    page.wait_for(f"{saved}?.length === 2")
    assert page.eval(f"{saved}.map(f => f.name)") == ["failed.txt", "new.txt"]
    assert page.eval("window.freehandStorage.flush()")
    page.call("Page.reload")
    page.wait_for(f"!window.originalSendApi && typeof view !== 'undefined' && view.session === '{second or first}' "
                  "&& view.stream?.readyState === 1")
    if switch:
        check("Other conversation draft", ["other"])
        page.eval(f'openSession("{first}")')
    check(expected, ["failed", "new"])


@pytest.mark.parametrize(("switch", "fail", "message"), [
    pytest.param(False, True, "First message", id="config-error"),
    pytest.param(False, True, "", id="file-only"),
    pytest.param(True, True, "First message", id="switch-before-error"),
    pytest.param(True, False, "First message", id="switch-before-success"),
])
def test_first_message_stays_with_its_session_during_config(page, tmp_path, switch, fail, message):
    session.set_trust(tmp_path, True)
    other = timeline.long_session(1) if switch else None
    original = page.eval("draftKey()")
    page.eval("view.overview.ready = true; chooseNext('reasoning_effort', "
              "nextModel().reasoning_effort === 'high' ? 'low' : 'high'); "
              f"input.value = {json.dumps(message)}; view.files = [{{name:'first.txt', text:'contents'}}]; grow(); "
              "window.originalApi = api; window.sent = []; api = async (path, body) => { "
              "if (path.endsWith('/message')) { sent.push(path); return {result:'sent'}; } "
              "if (path.endsWith('/config')) await new Promise((resolve, reject) => "
              "window.finishConfig = {resolve, reject}); return originalApi(path, body); }; void send()")
    try:
        page.wait_for("Boolean(window.finishConfig)")
        created = page.eval("view.session")
        assert created and created != original
        if switch:
            page.eval(f'openSession("{other}")')
            page.eval("input.value = 'Other draft'; grow()")
        page.eval("finishConfig.reject(new Error('Cannot save effort'))" if fail else "finishConfig.resolve()")
        page.wait_for("!view.sending")
    finally:
        page.eval("api = originalApi")
    assert page.eval("sent") == []
    if switch:
        assert page.eval("input.value") == "Other draft"
        assert page.eval("view.files") == []
        page.eval(f'openSession("{created}")')
    assert page.eval("input.value") == message
    assert page.eval("view.files") == [{"name": "first.txt", "text": "contents"}]
    assert not page.eval(f"hasDraft({json.dumps(original)})")


@pytest.mark.parametrize("stage", ["creating", "connecting"])
def test_navigation_during_first_send_keeps_the_two_drafts_separate(page, tmp_path, stage):
    session.set_trust(tmp_path, True)
    other = timeline.long_session(1)
    original = page.eval("draftKey()")
    page.eval("view.overview.ready = true; window.sent = []; window.originalApi = api; "
              "window.originalStream = EventSource; window.originalCreate = createSession")
    try:
        if stage == "creating":
            page.eval("createSession = async () => { const id = await originalCreate(); "
                      "await new Promise(resolve => window.resumeCreation = resolve); return id; }")
        else:
            # The input has moved to the session, but its event stream has not received a greeting yet.
            page.eval("window.EventSource = function () { window.EventSource = originalStream; "
                      "window.connecting = view.session; return {close() {}}; }")
        page.eval("api = async (path, body) => { if (!path.endsWith('/message')) return originalApi(path, body); "
                  "sent.push(path); throw new Error('Unexpected send'); }; "
                  "input.value = 'First message'; view.files = [{name:'first.txt', text:'first'}]; grow(); void send()")
        page.wait_for("Boolean(window.resumeCreation || window.connecting)")
        owner = original if stage == "creating" else page.eval("connecting")
        page.eval(f'openSession("{other}")')
        page.eval("input.value = 'Other draft'; view.files = [{name:'other.txt', text:'other'}]; grow()")
        if stage == "creating":
            page.eval("resumeCreation()")
        page.wait_for("!view.sending")
    finally:
        page.eval("api = originalApi; createSession = originalCreate; window.EventSource = originalStream")
    assert page.eval("sent") == []
    assert page.eval("view.session") == other
    assert page.eval("input.value") == "Other draft"
    assert page.eval("view.files.map(f => f.name)") == ["other.txt"]
    assert page.eval(f"drafts[{json.dumps(owner)}]") == "First message"
    assert page.eval(f"draftFiles[{json.dumps(owner)}].map(f => f.name)") == ["first.txt"]


def test_opening_another_chat_while_a_send_waits_for_the_project_cancels_delivery(page, tmp_path):
    other = timeline.long_session(1)
    page.eval("window.originalApi = api; window.sent = []; api = async (path, body) => { "
              "if (path.endsWith('/message')) { sent.push(path); throw Error('Unexpected send'); } "
              "if (path.startsWith('/api/state?cwd=') && !window.resumeProject) "
              "await new Promise(resolve => window.resumeProject = resolve); return originalApi(path, body); }; "
              f"void openFolder({json.dumps(str(tmp_path))}); view.overview.ready = true; "
              "window.originalKey = draftKey(); input.value = 'First message'; grow(); void send()")
    try:
        page.wait_for("Boolean(window.resumeProject) && view.sending")
        page.eval(f'openSession("{other}")')
        page.eval("input.value = 'Other draft'; grow(); resumeProject()")
        page.wait_for("!view.sending")
    finally:
        page.eval("api = originalApi")
    assert page.eval("sent") == []
    assert page.eval("input.value") == "Other draft"
    assert page.eval("drafts[originalKey]") == "First message"
