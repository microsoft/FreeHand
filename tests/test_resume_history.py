"""Resume must retain the final user turn even when it exceeds the replay-entry budget."""
import io
import json

import pytest
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from freehand import session, tui, ui
from pty_driver import Pty, environment
from test_tui_fixes import long_session


def long_single_turn_session(tmp_path, earlier_turns=0):
    d = long_session(tmp_path, earlier_turns + 1)
    with (d / "log" / "journal.jsonl").open("a") as f:
        for i in range(ui.REPLAY_STEPS + 5):
            f.write(json.dumps({"kind": "assistant", "text": f"saved progress {i}"}) + "\n")
        f.write(json.dumps({"kind": "assistant", "text": "final saved answer"}) + "\n")
    return d


@pytest.mark.parametrize("fullscreen", [False, True])
@pytest.mark.parametrize("earlier_turns", [0, 3])
def test_resume_preserves_a_final_turn_longer_than_the_replay_limit(tmp_path, fullscreen, earlier_turns):
    d = long_single_turn_session(tmp_path, earlier_turns)
    out = tui.ScreenLog() if fullscreen else io.StringIO()
    app = ui.Interactive(d, tmp_path, console=Console(file=out, force_terminal=fullscreen, width=100),
                         pt_output=DummyOutput())
    if fullscreen:
        app.log, app.logc = out, tui.LogConsole(app.c, out)
        app.renderer.logc, app.renderer.live_blocks = app.logc, True
    app.banner()
    text = "\n".join(out.lines) if fullscreen else out.getvalue()
    assert f"message {earlier_turns}" in text
    assert "saved progress 0" in text and "final saved answer" in text
    assert "Resumed ·" in text
    assert app.hidden_steps == 2 * earlier_turns
    if earlier_turns:
        assert "message 0" not in text


def test_continue_replays_a_long_saved_turn_before_any_new_input(tmp_path, isolated_home):
    session.set_trust(tmp_path, True)
    session.save_setting("auth", "none")
    session.save_setting("api_base", "http://127.0.0.1:1")
    long_single_turn_session(tmp_path)
    term = Pty(["-c"], tmp_path, environment(tmp_path, isolated_home))
    try:
        term.wait_for("final saved answer")
        term.wait_for("Resumed")
        term.send("\x04")
        assert term.wait_exit() == 0
    finally:
        term.close()
