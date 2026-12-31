"""Global conversation preferences change between turns, without editing session files."""
import pytest

import browser_ui as ui
import test_server as api
import test_web_timeline as timeline
from freehand import session

client = api.client
page = timeline.page
KEY = "request_user_input"
SWITCH = "#dialog .question-setting .switch"


@pytest.mark.parametrize(('key', 'default'), [('progress_updates', True), (KEY, True), ('next_question', False)])
def test_global_preferences_follow_existing_new_and_reopened_conversations(client, tmp_path, key, default):
    session.set_trust(tmp_path, True)

    def create():
        sid = client.request("/api/sessions", {})[1]["id"]
        return client.hub.controller(sid)

    idle, working = create(), create()
    original = (working.dir / 'config.json').read_bytes()
    assert working.state()[key] is idle.state()[key] is default
    assert client.request('/api/settings', {'key': key, 'value': 0})[0] == 400
    path = f'/api/sessions/{idle.dir.name}/config'
    assert client.request(path, {'key': key, 'value': 1})[0] == 409
    with working.lock:
        working.busy = True
    status, result = client.request('/api/settings', {'key': key, 'value': not default})
    assert status == 200 and result['values'][key] is not default
    assert session.read_settings()[key] is not default
    assert idle.state()[key] is not default and working.state()[key] is default
    assert KEY in working.agent.prompt and KEY in [t['name'] for t in working.agent.tools]
    new = create()
    assert new.state()[key] is not default
    with working.lock:
        working.busy = False
        assert working.apply_pending() is None
    assert working.state()[key] is not default
    if key == KEY:
        assert KEY not in working.agent.prompt and KEY not in [t['name'] for t in working.agent.tools]
    assert (working.dir / 'config.json').read_bytes() == original
    working.closed = True
    del client.hub.controllers[working.dir.name]
    reopened = client.hub.controller(working.dir.name)
    assert reopened.state()[key] is not default
    assert client.request('/api/settings', {'key': key, 'value': None})[0] == 200
    assert reopened.state()[key] is idle.state()[key] is new.state()[key] is default
    assert KEY in reopened.agent.prompt and KEY in [t['name'] for t in reopened.agent.tools]


def test_proactive_questions_and_mobile_layout(page, tmp_path):
    session.set_trust(tmp_path, True)
    page.eval("api('/api/sessions', {}).then(made => openSession(made.id)).then(() => true)")
    page.wait_for("Boolean(view.session && view.state)")
    config = session.sessions_dir() / page.eval("view.session") / "config.json"
    original = config.read_bytes()
    page.eval("freehandLanguage('zh'); void openSettings('defaults')")
    page.wait_for("document.querySelector('.question-setting')?.textContent.includes('主动提问')")
    assert page.eval(f"document.querySelector('{SWITCH}')?.getAttribute('aria-checked')") == 'true'
    assert '允许模型在执行任务时主动向你提问。' in page.eval("document.querySelector('.question-setting').innerText")
    assert '所有会话' in page.eval("document.querySelector('.conversation-note').innerText")
    assert not page.eval("document.querySelector('.communication-scope, .question-scope, .progress-scope')")
    ui.click(page, SWITCH)
    page.wait_for("view.state.request_user_input === false")
    assert session.read_settings()[KEY] is False and config.read_bytes() == original
    assert page.eval("view.state.progress_updates && !view.state.next_question")
    ui.review_screenshots(page, 'question-settings')
    page.set_viewport(390, 844)
    assert page.eval("['.conversation-note','.question-setting'].every(s => {const e = document.querySelector(s); "
                     "return e.scrollWidth <= e.clientWidth})")
    ui.review_screenshots(page, 'question-settings-mobile')


def test_proactive_questions_without_an_open_conversation(page):
    page.eval("void openSettings('defaults')")
    page.wait_for(f"Boolean(document.querySelector('{SWITCH}'))")
    assert page.eval("document.querySelector('.question-scope')") is None
    assert page.eval(f"document.querySelector('{SWITCH}').getAttribute('aria-checked')") == 'true'
    ui.click(page, SWITCH)
    page.wait_for(f"document.querySelector('{SWITCH}').getAttribute('aria-checked') === 'false'")
    assert session.read_settings()[KEY] is False
    ui.key(page, 'Escape')
    page.wait_for('!dialog.open')
    page.eval("void openSettings('defaults')")
    page.wait_for(f"document.querySelector('{SWITCH}')?.getAttribute('aria-checked') === 'false'")
    ui.click(page, SWITCH)
    page.wait_for(f"document.querySelector('{SWITCH}').getAttribute('aria-checked') === 'true'")
    assert session.read_settings()[KEY] is True


def test_open_terminal_reads_new_preferences_before_its_next_turn(tmp_path, isolated_home):
    import io

    from rich.console import Console

    from fakes import FakeResponses, say
    from freehand import ui
    from freehand.runtime import progress

    srv = FakeResponses([[say("First.")], [say("Second.")]])
    try:
        session.set_trust(tmp_path, True)
        session.save_setting("session_titles", "off")
        session.save_setting("api_base", srv.url)
        directory = session.create(tmp_path, interactive=True)
        app = ui.Interactive(directory, tmp_path, console=Console(file=io.StringIO()))
        assert app.send("First")
        session.save_setting(KEY, False)
        session.save_setting("progress_updates", False)
        assert app.send("Second")
        first, second = srv.requests[:2]
        assert KEY in first["instructions"] and progress.PROMPT in first["instructions"]
        assert KEY not in second["instructions"] and progress.PROMPT not in second["instructions"]
        assert KEY not in [tool["name"] for tool in second["tools"]]
    finally:
        srv.close()


def test_global_change_during_a_tool_loop_waits_for_the_next_turn(client, tmp_path):
    from fakes import FakeResponses, call, say
    from freehand.runtime import progress
    from repl_driver import wait_until

    def change_during_turn(body):
        for key in (KEY, 'progress_updates'):
            assert client.request('/api/settings', {'key': key, 'value': False})[0] == 200
        return [call('bash', 1, command='echo ready')]

    srv = FakeResponses([change_during_turn, [say('First.')], [say('Second.')]])
    try:
        session.set_trust(tmp_path, True)
        session.save_setting('session_titles', 'off')
        session.save_setting('api_base', srv.url)
        sid = client.request('/api/sessions', {})[1]['id']
        controller = client.hub.controller(sid)
        controller.send('First')
        wait_until(lambda: not controller.busy, what='the first turn')
        assert not controller.state()[KEY] and not controller.state()['progress_updates']
        controller.send('Second')
        wait_until(lambda: not controller.busy, what='the second turn')
        assert len(srv.requests) == 3
        for request, enabled in zip(srv.requests, (True, True, False)):
            assert (KEY in request['instructions']) is enabled
            assert (KEY in [tool['name'] for tool in request['tools']]) is enabled
            assert (progress.PROMPT in request['instructions']) is enabled
    finally:
        srv.close()
