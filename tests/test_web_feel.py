"""How the page answers the hand: what opens moves in, what is done can be undone, and nothing is left half-said."""
from __future__ import annotations

import json

import browser_ui as ui
import test_web_timeline as timeline
from freehand import session as sessions

page = timeline.page

MOTION = {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]}
STILL = {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]}
RUNNING = "(node) => node.getAnimations().filter(a => a.playState === 'running').map(a => a.animationName "
RUNNING += "|| a.transitionProperty)"


def moving(page, selector):
    return page.eval(f"({RUNNING})(document.querySelector({json.dumps(selector)}))")


def session(page, folder):
    """A session of this page's own, made without a model call."""
    sessions.set_trust(folder, True)
    page.eval("api('/api/sessions', {}).then((made) => openSession(made.id)).then(() => true)")
    page.wait_for("Boolean(view.session && view.state)")
    return page.eval("view.session")


def test_a_menu_grows_from_its_control_and_a_dialog_comes_forward(page, tmp_path):
    page.call("Emulation.setEmulatedMedia", MOTION)
    session(page, tmp_path)
    ui.click(page, "#more")
    page.wait_for("Boolean(document.querySelector('.pop'))")
    assert "pop-in" in moving(page, ".pop")
    # from the side it opened on, at the middle of the button: below the header, so from its top edge
    assert page.eval("document.querySelector('.pop').style.transformOrigin").endswith(" top")
    page.eval("closeMenus()")
    ui.click(page, "#model")
    page.wait_for("Boolean(document.querySelector('.pop.models'))")
    assert page.eval("document.querySelector('.pop.models').style.transformOrigin").endswith(" bottom")
    page.eval("closeMenus()")

    ui.click(page, "#settings")
    page.wait_for("dialog.open")
    assert "opacity" in moving(page, "#dialog")
    page.wait_for("getComputedStyle(dialog).opacity === '1'")
    page.eval("dialog.close()")
    # closed, it fades for a moment but is out of the pointer's way at once: the page under it takes the click
    assert page.eval("!dialog.open && getComputedStyle(dialog).pointerEvents === 'none'")
    ui.click(page, "#input")
    assert page.eval("document.activeElement.id") == "input"

    page.eval("toast('saved')")
    assert "toast-in" in moving(page, ".toast")
    page.wait_for("document.querySelector('.toast.out') !== null", timeout=5)
    page.wait_for("document.querySelector('.toast') === null", timeout=5)


def test_reduced_motion_leaves_everything_still(page, tmp_path):
    page.call("Emulation.setEmulatedMedia", STILL)
    session(page, tmp_path)
    ui.click(page, "#more")
    page.wait_for("Boolean(document.querySelector('.pop'))")
    assert moving(page, ".pop") == []
    page.eval("closeMenus()")
    ui.click(page, "#settings")
    page.wait_for("dialog.open")
    assert moving(page, "#dialog") == [] and page.eval("getComputedStyle(dialog).opacity") == "1"
    page.eval("dialog.close(); toast('saved')")
    assert moving(page, ".toast") == []


def test_buttons_give_under_the_pointer(page):
    page.call("Emulation.setEmulatedMedia", MOTION)
    at = page.eval("(() => { const r = $('settings').getBoundingClientRect(); "
                   "return [r.x + r.width / 2, r.y + r.height / 2]; })()")
    page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": at[0], "y": at[1]})
    page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": at[0], "y": at[1], "button": "left",
                                           "clickCount": 1})
    try:
        page.wait_for("getComputedStyle($('settings')).backgroundColor !== 'rgba(0, 0, 0, 0)'", timeout=3)
        assert page.eval("$('settings').matches(':active')")
    finally:
        page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": at[0], "y": at[1], "button": "left",
                                               "clickCount": 1})
    page.wait_for("dialog.open")


def test_new_session_is_marked_only_while_no_session_is_open(page, tmp_path):
    assert page.eval("$('new').getAttribute('aria-current')") == "page"
    session(page, tmp_path)
    assert page.eval("$('new').getAttribute('aria-current')") is None
    # one place is marked in the sidebar, not two
    assert page.eval("getComputedStyle($('new')).backgroundColor") == "rgba(0, 0, 0, 0)"
    page.eval("clearSession()")
    assert page.eval("$('new').getAttribute('aria-current')") == "page"


def test_one_turn_has_no_rail_of_marks_beside_it(page):
    page.eval(f"drawHistory({json.dumps(timeline.history(1))})")
    page.wait_for("document.querySelectorAll('#log > .you').length === 1")
    page.eval("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")
    assert page.eval("document.querySelector('.timeline').hidden")
    assert page.eval("document.querySelectorAll('.timeline-mark').length") == 0
    page.eval(f"drawHistory({json.dumps(timeline.history(2))})")
    page.wait_for("!document.querySelector('.timeline').hidden")
    assert page.eval("document.querySelectorAll('.timeline-mark').length") == 2


def test_the_model_in_use_is_listed_where_the_service_lists_none(page):
    page.eval("view.models = []; prefetchModels = async () => {}; view.next = {model: 'local-model'}; "
              "pickModelAndEffort()")
    assert page.eval("[...document.querySelectorAll('.model-list button')].map(b => b.title)") == ["local-model"]
    assert page.eval("document.querySelector('.model-list button .name').textContent") == "Local Model"
    assert "does not list its models" in page.eval("document.querySelector('.model-list .empty').textContent")
    assert page.eval("document.querySelectorAll('.model-list .star').length") == 1
    # nothing to list at all: nothing to star either
    page.eval("closeMenus(); view.next = {model: ''}; view.overview.model = ''; pickModelAndEffort()")
    assert page.eval("document.querySelectorAll('.model-list button').length") == 0
    assert page.eval("document.querySelectorAll('.model-list .star').length") == 0
    page.eval("closeMenus()")


def test_archiving_and_deleting_can_be_undone_from_the_toast(page, tmp_path):
    sid = session(page, tmp_path)
    page.eval(f"void flagSession({json.dumps(sid)}, 'archived', true)")
    page.wait_for("view.state.archived && Boolean(document.querySelector('.toast button'))")
    ui.click(page, ".toast button")
    page.wait_for("!view.state.archived")
    # the undo itself offers none: one step back, not a loop
    page.wait_for("[...document.querySelectorAll('.toast')].some(t => /back in the list/i.test(t.textContent))")
    assert page.eval("document.querySelector('.toast button')") is None

    page.eval(f"void deleteSession({json.dumps(sid)}, 'a title')")
    page.wait_for("dialog.open && Boolean(dialog.querySelector('.btn.danger'))")
    ui.click(page, "#dialog .btn.danger")
    page.wait_for("view.session === null && Boolean(document.querySelector('.toast button'))")
    ui.click(page, ".toast button")
    page.wait_for(f"view.session === {json.dumps(sid)}")
    assert page.eval("fetch('/api/workbench/trash').then(r => r.json()).then(d => d.items.length)") == 0


def test_back_to_latest_travels_and_keeps_following(page, tmp_path):
    page.call("Emulation.setEmulatedMedia", MOTION)
    session(page, tmp_path)                               # the button belongs to an open session
    page.eval(f"drawHistory({json.dumps(timeline.history(40))})")
    page.wait_for("log.scrollHeight > log.clientHeight * 2")
    page.eval("log.scrollTop = 0")
    page.wait_for("!$('latest').hidden && view.stuck === false")
    ui.click(page, "#latest")
    assert page.eval("view.stuck") is True                # what streams in during the trip stays followed
    page.wait_for("fromBottom() < 2 && $('latest').hidden")


def test_making_a_connection_the_default_moves_its_badge_and_says_so(page, monkeypatch):
    monkeypatch.setattr("freehand.ui._fetch_models", lambda cfg: [])
    from freehand import connections
    from freehand.runtime import auth, providers
    for env in ("OPENROUTER_API_KEY", "DEEPSEEK_API_KEY"):
        auth.Store().set_api_key(env, "sk-x")
    chat = {"provider": providers.CHAT}
    connections.mutate({"operation": "save", "name": "OpenRouter", "default": True, "config": {**chat,
        "api_base": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY", "model": "a/b"}})
    connections.mutate({"operation": "save", "name": "DeepSeek", "config": {**chat,
        "api_base": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY", "model": "deepseek-v4-pro"}})
    page.eval("void openSettings('account')")
    page.wait_for("Boolean(document.querySelector('#dialog .model-conn .svc-default'))")
    row = "[...document.querySelectorAll('#dialog .model-conn')].find(c => c.querySelector('b').textContent === NAME)"
    deepseek, openrouter = row.replace("NAME", "'DeepSeek'"), row.replace("NAME", "'OpenRouter'")
    hero = "document.querySelector('#dialog .models-hero .status').textContent"
    assert page.eval(hero).startswith("OpenRouter")
    assert page.eval(f"Boolean({openrouter}.querySelector('.svc-default'))")
    assert page.eval(f"{deepseek}.querySelector('button').textContent") == "Make default"
    page.eval(f"{deepseek}.querySelector('button').click()")
    page.wait_for(f"{hero}.startsWith('DeepSeek')")
    page.wait_for("[...document.querySelectorAll('.toast')].some(t => t.textContent.includes('will use DeepSeek'))")
    assert page.eval(f"Boolean({deepseek}.querySelector('.svc-default'))")
    assert page.eval(f"{openrouter}.querySelector('button').textContent") == "Make default"
    assert "deepseek" in sessions.read_settings()["api_base"]


def test_chinese_covers_the_settings_pages_and_the_pickers(page):
    page.eval("freehandLanguage('zh')")
    assert page.eval("document.documentElement.lang") == "zh-CN"
    ui.click(page, "#settings")
    page.wait_for("Boolean(document.querySelector('#dialog .page-head'))")
    page.eval("document.querySelector('#dialog nav button[data-tab=\"account\"]').click()")
    page.wait_for("document.querySelector('#dialog .pane').textContent.includes('选择你有账户的服务')")
    text = page.eval("document.querySelector('#dialog .page-head').textContent + "
                     "document.querySelector('#dialog .pane').textContent")
    for english in ("auth.json in", "Continue with ChatGPT", "Add a key", "API key", "The services", "Service",
                    "Make default", "New conversations", "Advanced"):
        assert english not in text, english
    page.eval("document.querySelector('#dialog nav button[data-tab=\"defaults\"]').click()")
    page.wait_for("document.querySelector('#dialog .pane').textContent.includes('进度汇报')")
    text = page.eval("document.querySelector('#dialog .pane').textContent")
    for english in ("thinking", "colours", "notification", "quiet", "hidden"):
        assert english not in text, english
    page.eval("dialog.close(); view.models = ['alpha']; prefetchModels = async () => {}; pickModelAndEffort()")
    page.wait_for("document.querySelector('.pop.models input').placeholder === '搜索模型'")
    page.wait_for("document.querySelector('.model-list .star').title.startsWith('加入收藏')")
    page.eval("closeMenus(); toast('archived: out of the list, and found by search', ['Undo', () => {}])")
    page.wait_for("document.querySelector('.toast').textContent.includes('已归档')")
    assert page.eval("document.querySelector('.toast button').textContent") == "撤销"
    assert page.eval("document.getElementById('hide-side').title").startswith("隐藏侧栏")
    # the first page a new person sees, before any model is connected
    page.eval("view.overview.ready = false; drawHistory([])")
    page.wait_for("document.querySelector('#log .welcome').textContent.includes('更多服务')")
    text = page.eval("document.querySelector('#log .welcome').textContent")
    for english in ("Pick the service", "More services", "Use your", "talks to the service"):
        assert english not in text, english


def test_a_reply_flows_in_at_a_pace_a_person_can_read(page, tmp_path):
    # A burst from the model is not shown in one go: it flows in over a second or so, keeps flowing after its block
    # has ended, and is only then finished off (its copy button). Stopped, what it had is there at once.
    page.call("Emulation.setEmulatedMedia", MOTION)
    session(page, tmp_path)
    burst = "word " * 240 + "THE END"
    page.eval(f"""showEvent({{type: "model_call"}}); showEvent({{type: "reasoning", delta: {json.dumps(burst)}}});
                 showEvent({{type: "text", delta: {json.dumps(burst)}}}); true""")
    page.eval("new Promise((done) => setTimeout(done, 300))")
    shown = page.eval("view.text.shown")
    assert 0 < shown < len(burst) / 2
    assert page.eval("log.querySelector('.say.think')") is None
    page.eval('showEvent({type: "block_end"}); true')
    reply = "[...log.querySelectorAll('.say:not(.think)')].pop()"
    assert page.eval(f"{reply}.dataset.raw") == burst        # copied in full even while it still flows
    assert page.eval(f"!{reply}.textContent.includes('THE END') && !{reply}.querySelector('.copy-all')")
    page.wait_for(f"!view.paced.size && {reply}.textContent.includes('THE END') && "
                  f"Boolean({reply}.querySelector('.copy-all'))", timeout=6)
    assert page.eval("log.querySelector('.say.think')") is None

    page.eval(f"""showEvent({{type: "model_call"}}); showEvent({{type: "text", delta: {json.dumps(burst)}}});
                 showEvent({{type: "turn_end", status: "interrupted"}}); true""")
    assert page.eval(f"{reply}.textContent.includes('THE END') && !view.paced.size")

    page.call("Emulation.setEmulatedMedia", STILL)              # with reduced motion it is simply there
    page.eval(f"""showEvent({{type: "model_call"}}); showEvent({{type: "text", delta: {json.dumps(burst)}}});
                 showEvent({{type: "block_end"}}); true""")
    assert page.eval(f"{reply}.textContent.includes('THE END') && !view.paced.size")


DRAG = """((type) => {
  const transfer = new DataTransfer();
  transfer.items.add(new File(['bytes'], 'notes.txt', {type: 'text/plain'}));
  document.body.dispatchEvent(new DragEvent(type, {dataTransfer: transfer, bubbles: true, cancelable: true}));
  return true;
})"""
RING = "getComputedStyle($('composer'), '::before')"
TURNING = "document.getAnimations().filter(a => a.effect?.target === $('composer') " \
          "&& a.effect.pseudoElement === '::before').map(a => a.animationName)"


def test_files_held_over_the_window_ring_the_input_in_the_logos_colours(page, tmp_path):
    page.call("Emulation.setEmulatedMedia", MOTION)
    session(page, tmp_path)
    assert page.eval(f"{RING}.content") == "none"
    page.eval(f"{DRAG}('dragenter')")
    assert page.eval("$('composer').classList.contains('drop')")
    assert page.eval("getComputedStyle($('composer')).outlineStyle") == "none"
    assert "conic-gradient" in page.eval(f"{RING}.backgroundImage")
    assert "drop-turn" in page.eval(TURNING)
    ui.review_screenshots(page, "composer-drop")
    page.call("Emulation.setEmulatedMedia", STILL)
    assert "conic-gradient" in page.eval(f"{RING}.backgroundImage") and page.eval(TURNING) == []
    page.eval(f"{DRAG}('dragleave')")
    assert not page.eval("$('composer').classList.contains('drop')")
    assert page.eval(f"{RING}.content") == "none"


def test_the_header_shows_what_the_session_used_and_how_fast_it_answered(page, tmp_path):
    session(page, tmp_path)
    page.eval("""setState({...view.state, model_calls: 3, context_tokens: 12000, context_window: 200000,
                 cost: "$0.17", usage: {input_tokens: 407629, cached_tokens: 375000, cache_write_tokens: 1500,
                 output_tokens: 25150, reasoning_tokens: 51265, model_calls: 3, cost_usd: 0.167224,
                 cost_known: true, cache_hit: 0.92, ttft_s: 1.25, last_ttft_s: 0.9, speed_tps: 28.4}}); true""")
    page.wait_for("!$('stats').hidden")
    assert page.eval("$('stats').textContent") == "$0.17 · 28 tok/s"
    ui.click(page, "#stats")
    page.wait_for("Boolean(document.querySelector('.pop.stats'))")
    ui.review_screenshots(page, "session-stats")
    text = page.eval("document.querySelector('.pop.stats').textContent")
    for expected in ("Session statistics", "Cost", "$0.17", "Input", "408K tokens", "1.5K written to cache",
                     "Cache hit", "92.0%", "Output", "reasoning", "Speed", "28 tok/s", "First token", "1.3s",
                     "Context", "12.0K of 200K", "Model calls"):
        assert expected in text, expected
    # DeepSeek's peak hours are read in the browser's local time from the UTC windows and the holiday calendar
    fixed = "new Date(%s)"
    assert page.eval(f"peakInfo({{windows: [[60, 240], [360, 600]], holidays: []}}, "
                     f"{fixed % repr('2026-12-07T02:00:00Z')}).active") is True
    assert page.eval(f"peakInfo({{windows: [[60, 240], [360, 600]], holidays: []}}, "
                     f"{fixed % repr('2026-12-07T05:00:00Z')}).active") is False
    assert page.eval(f"peakInfo({{windows: [[60, 240], [360, 600]], holidays: []}}, "
                     f"{fixed % repr('2026-12-05T02:00:00Z')}).active") is False
    page.eval("closeMenus()")
    page.eval("""setState({...view.state, peak: {windows: [[60, 240], [360, 600]], holidays: [],
                 schedule: "Mon–Fri, UTC; Chinese public holidays are off-peak"}}); true""")
    page.wait_for("$('stats').textContent.includes('peak')")
    ui.click(page, "#stats")
    page.wait_for("Boolean(document.querySelector('.pop.stats'))")
    ui.review_screenshots(page, "session-stats-peak")
    text = page.eval("document.querySelector('.pop.stats').textContent")
    assert "Pricing window" in text and ("Peak" in text or "Off-peak" in text)
    # the rows that carry numbers are translated by pattern, not only by their labels
    page.eval("freehandLanguage('zh')")
    page.wait_for("document.querySelector('.pop.stats').textContent.includes('会话统计')")
    text = page.eval("document.querySelector('.pop.stats').textContent")
    for expected in ("费用", "缓存命中", "92.0%", "已写入缓存", "平均，最近", "占窗口",
                     "计费时段", "中国法定节假日为低谷价"):
        assert expected in text, expected
    assert "高峰" in text or "低谷" in text
    page.eval("freehandLanguage('en')")
    page.eval("closeMenus()")
    # the wider chip still fits the header on a phone, without pushing the page sideways
    page.set_viewport(390, 760)
    assert page.eval("$('stats').checkVisibility()")
    assert page.eval("document.documentElement.scrollWidth <= innerWidth")
    # a session that has not called a model, and has no peak schedule, has nothing to tell
    page.eval("setState({...view.state, usage: {model_calls: 0}, peak: null}); true")
    assert page.eval("$('stats').hidden")
