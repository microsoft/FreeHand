"""Full-screen model switches refresh the welcome already visible above the conversation."""
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from freehand import session, tui, ui


def test_model_and_effort_refresh_the_existing_banner(tmp_path, monkeypatch):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=False, width=100)
    screen = tui.LogConsole(console, log)
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, console=console, pt_output=DummyOutput())
    app.log, app.logc = log, screen
    monkeypatch.setattr(app, "models", lambda: ["gpt-6.1-sol", "gpt-6.3-astra"])
    app.banner()
    app.say("keep this line")
    assert "gpt-6.1-sol" in "\n".join(log.lines)
    app.command("/model gpt-6.3-astra")
    assert "gpt-6.3-astra · high" in "\n".join(log.lines)
    app.command("/effort low")
    for width in (100, 80):
        screen.reflow(width)
        shown = "\n".join(log.lines)
        assert "gpt-6.3-astra · low" in shown and "gpt-6.1-sol" not in shown
        assert shown.count("Freehand  v") == shown.count("keep this line") == 1
