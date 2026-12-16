"""Only the person's local, unsent terminal text may be restored."""
from __future__ import annotations

import io

from rich.console import Console

from fakes import FakeResponses, say
from freehand import drafts, session, ui
from repl_driver import Driver, wait_until


def test_unsent_first_draft_is_resumable_but_not_submitted(tmp_path):
    srv = FakeResponses([[say('done')]])
    try:
        session.save_setting('api_base', srv.url)
        session.save_setting('auto_title', False)
        folder = session.create(tmp_path, interactive=True)
        d = Driver(folder, tmp_path)
        try:
            d.send('not sent')
            wait_until(lambda: d.app.draft.text == 'not sent', timeout=5, what='draft on disk')
            assert session.for_cwd(tmp_path)[0]['path'] == folder
            assert session.all_sessions()[0]['path'] == folder
            assert not session.for_cwd(tmp_path, interactive_only=False)
            resumed = ui.Interactive(folder, tmp_path, console=Console(file=io.StringIO()))
            assert resumed.prefill == 'not sent' and not resumed.first and not srv.requests
            assert not resumed.agent.items
            d.turn(' now')
            assert len(srv.requests) == 1 and not drafts.saved(folder)
        finally:
            d.send('\x03')
            d.quit()
    finally:
        srv.close()


def test_two_terminals_do_not_erase_newer_text(tmp_path):
    a, b = drafts.Draft(tmp_path), drafts.Draft(tmp_path)
    a.save('one')
    assert a.path.stat().st_mode & 0o777 == 0o600
    assert b.load(a.path) == 'one'
    a.save('first terminal\nmore')
    b.save('second terminal')
    assert len(drafts.saved(tmp_path)) == 2
    b.save('')
    assert a.path.read_text() == 'first terminal\nmore'
    a.save('')
    assert not drafts.saved(tmp_path)


def test_draft_expands_paste_skips_private_input_and_honors_opt_out(tmp_path):
    folder = session.create(tmp_path, interactive=True)
    a = ui.Interactive(folder, tmp_path, console=Console(file=io.StringIO()))
    body = 'many lines\n' * 50
    a.save_draft(a.on_paste(body))
    assert a.draft.path.read_text().strip() == body.strip()
    a.save_draft('password=')
    assert not drafts.saved(folder)
    session.save_setting('save_drafts', False)
    b = ui.Interactive(folder, tmp_path, console=Console(file=io.StringIO()))
    b.save_draft('disabled')
    assert not drafts.saved(folder)
