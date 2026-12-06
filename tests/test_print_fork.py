"""`--fork` with `-p`: the headless run goes on in a copy and leaves the session it resumed as it was."""
from __future__ import annotations

from freehand import cli, session, ui


def test_print_mode_resume_with_fork_runs_in_a_copy(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    original = session.create(work, interactive=False, overrides={})
    ran = []

    def fake_headless(d, **kw):
        ran.append(d)
        return 0, "done"

    monkeypatch.setattr(ui, "run_headless", fake_headless)
    assert cli.main(["--resume", original.name, "--fork", "-p", "next step"]) == 0
    assert len(ran) == 1 and ran[0] != original
    assert f"Forked {original.name} into {ran[0].name}." in capsys.readouterr().err
    # without --fork the resumed session itself is used
    ran.clear()
    assert cli.main(["--resume", original.name, "-p", "next step"]) == 0
    assert ran == [original]
