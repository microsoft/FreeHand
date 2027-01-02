# not Bend: exercise prompt_toolkit event loop, threads, and policy wiring directly.
"""Event-driven TUI redraw pacing backed by policy/tui_redraw."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput

from freehand import questions, style, tui, tui_redraw_policy, ui
from test_terminal import DARK, Sized, plain
from test_tui_fixes import host, wait_until


def _notifying_host(**more):
    return host(footer_parts=lambda: ("m", None, ""), notifies_busy=True, **more)


def _exit_app(area: tui.InputArea) -> None:
    loop = area.app.loop
    if loop is not None and area.app.is_running:
        loop.call_soon_threadsafe(lambda: area.app.is_running and area.app.exit(result=""))


def test_policy_values_drive_input_area_configuration(monkeypatch):
    # Break the policy in-test to verify InputArea reads the generated Bend module directly.
    monkeypatch.setattr(tui_redraw_policy, "app_refresh_ms", lambda full_screen: 250 if full_screen else 0)
    monkeypatch.setattr(tui_redraw_policy, "size_poll_ms", lambda has_sigwinch: 0 if has_sigwinch else 750)
    with create_pipe_input() as inp:
        area = tui.InputArea(_notifying_host(), commands={}, files=None, history=InMemoryHistory(),
                             style=style.pt_style(DARK), log=tui.ScreenLog(), input=inp, output=Sized(80))
        try:
            assert area.app.refresh_interval == 0.25
            expected_poll = None if area._has_sigwinch() else 0.75
            assert area.app.terminal_size_polling_interval == expected_poll
        finally:
            area.close()
            area._animate_thread.join(1)
            assert not area._animate_thread.is_alive()


def test_full_screen_idle_has_zero_redraws_and_flash_expires_once():
    with create_pipe_input() as inp:
        screen = _notifying_host()
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        frames: list[tuple[str, str]] = []
        area.app.after_render += lambda app: frames.append((area.buffer.text, plain(area._footer())))
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3, what="initial render")
            # True idle must emit zero extra frames (no 0.12s or 1.0s heartbeat).
            time.sleep(0.1)
            idle_start = len(frames)
            time.sleep(0.55)
            assert len(frames) == idle_start, f"expected 0 idle redraws, got {len(frames) - idle_start}"

            # Keystrokes remain immediate.
            inp.send_text("z")
            wait_until(lambda: frames[-1][0] == "z", timeout=0.5, what="key redraw")

            # Short flash appears, clears promptly on expiry, and then returns to zero redraws.
            area.flash("temporary", 0.2)
            wait_until(lambda: "temporary" in frames[-1][1], timeout=0.3, what="flash show")
            wait_until(lambda: "temporary" not in frames[-1][1], timeout=0.6, what="flash expiry")
            after_flash = len(frames)
            time.sleep(0.35)
            assert len(frames) == after_flash

            # Overwriting a long flash with a shorter one wakes the animator and expires on the new deadline.
            area.flash("very-long", 5.0)
            wait_until(lambda: "very-long" in frames[-1][1], timeout=0.3)
            area.flash("shorter", 0.15)
            wait_until(lambda: "shorter" in frames[-1][1], timeout=0.3)
            wait_until(lambda: "shorter" not in frames[-1][1], timeout=0.5, what="overwritten flash expiry")
        finally:
            inp.send_text("\r")
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_busy_animation_paces_at_10fps_and_stops_cleanly_on_idle():
    with create_pipe_input() as inp:
        screen = _notifying_host()
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        frames: list[int] = []
        area.app.after_render += lambda app: frames.append(1)
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            screen.busy = True
            area.wake()
            wait_until(lambda: len(frames) >= 2, timeout=0.5, what="first busy frame")
            busy_start = len(frames)
            time.sleep(0.55)
            busy_delta = len(frames) - busy_start
            # 10 FPS over 0.55s yields ~5 frames (never 18+ from the old 30+8 Hz collision).
            assert 3 <= busy_delta <= 9, f"expected 10 FPS pacing (3..9 frames/0.55s), got {busy_delta}"

            screen.busy = False
            area.wake()
            time.sleep(0.15)
            settled = len(frames)
            time.sleep(0.4)
            assert len(frames) == settled, "busy -> idle left extra redraws"
        finally:
            screen.busy = False
            inp.send_text("\r")
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_deferred_question_waits_for_typing_pause_and_flash_can_coexist(monkeypatch):
    monkeypatch.setattr(tui, "TYPING_PAUSE", 0.25)
    with create_pipe_input() as inp:
        lock = threading.RLock()
        area_box: list[tui.InputArea] = []

        def changed():
            if area_box:
                area_box[0].app.invalidate()
                area_box[0].wake()

        qbox = questions.Questions(lock, changed, lambda text: None)
        screen = _notifying_host(questions=qbox)
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        area_box.append(area)
        frames: list[tuple[str, str]] = []
        area.app.after_render += lambda app: frames.append((area.buffer.text, plain(area._footer())))
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            # Start typing so a newly arrived question is deferred by TYPING_PAUSE.
            inp.send_text("a")
            wait_until(lambda: area.buffer.text == "a", timeout=0.5)
            qbox({"wait": False, "questions": [{"title": "Pick one", "options": ["Yes", "No"]}]}, lambda: None)
            # Also arm a shorter flash concurrently to ensure both deadlines fire in order.
            area.flash("short-flash", 0.1)
            wait_until(lambda: "short-flash" in frames[-1][1], timeout=0.3)
            # Keep typing once to push TYPING_PAUSE out; question must not open yet.
            time.sleep(0.12)
            assert area.question is None
            inp.send_text("b")
            wait_until(lambda: area.buffer.text == "ab", timeout=0.5)
            wait_until(lambda: "short-flash" not in frames[-1][1], timeout=0.4, what="concurrent flash expiry")
            # Now stop typing: question opens automatically right after TYPING_PAUSE.
            wait_until(lambda: area.question is not None, timeout=0.8, what="deferred question popup")
            assert area.question["questions"][0]["title"] == "Pick one"
        finally:
            _exit_app(area)
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_legacy_non_notifying_host_stays_idle_at_zero_and_animates_on_busy():
    # Plain SimpleNamespace hosts without notifies_busy still wake on direct .busy mutation.
    with create_pipe_input() as inp:
        screen = host(footer_parts=lambda: ("m", None, ""))
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        frames: list[int] = []
        area.app.after_render += lambda app: frames.append(1)
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            time.sleep(0.1)
            idle_start = len(frames)
            time.sleep(0.35)
            assert len(frames) == idle_start
            screen.busy = True
            start = len(frames)
            wait_until(lambda: len(frames) >= start + 3, timeout=0.7, what="legacy busy animation")
        finally:
            screen.busy = False
            inp.send_text("\r")
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_pre_read_flash_and_rapid_busy_flapping_with_close_race():
    with create_pipe_input() as inp:
        screen = _notifying_host()
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        # Arm a flash before read() starts (matches Interactive.make_prompt config warning).
        area.flash("early-warning", 0.6)
        frames: list[str] = []
        area.app.after_render += lambda app: frames.append(plain(area._footer()))
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: frames and "early-warning" in frames[-1], timeout=2, what="pre-read flash shown")
            wait_until(lambda: "early-warning" not in frames[-1], timeout=2.0, what="pre-read flash expires")
            # Adverse concurrency: rapid busy/idle flapping interleaved with flashes while closing.
            for i in range(30):
                screen.busy = (i % 2 == 0)
                area.wake()
                if i % 5 == 0:
                    area.flash(f"flap-{i}", 0.05)
            screen.busy = False
            area.wake()
        finally:
            area.close()
            _exit_app(area)
            runner.join(2)
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_slam_suppresses_animate_redraws_and_resumes_busy_after_slam():
    with create_pipe_input() as inp:
        screen = _notifying_host()
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        frames: list[int] = []
        area.app.after_render += lambda app: frames.append(1)
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            # Holding a sentinel slam suppresses _animate even when busy=True.
            area.slam = object()  # type: ignore[assignment]
            screen.busy = True
            area.wake()
            time.sleep(0.1)
            held = len(frames)
            time.sleep(0.3)
            assert len(frames) == held, "animate should not redraw while slam owns the stage"
            area.slam = None
            area.wake()
            wait_until(lambda: len(frames) >= held + 2, timeout=0.6, what="busy resumes after slam")
        finally:
            area.slam = None
            screen.busy = False
            inp.send_text("\r")
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_follow_output_blocks_when_idle_and_wakes_on_expand_and_tool_file(tmp_path):
    from freehand import session
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput())
    # Busy property works safely on object.__new__(Interactive) too.
    bare = object.__new__(ui.Interactive)
    assert bare.busy is False
    bare.busy = True
    assert bare.busy is True

    changed = threading.Event()
    block = SimpleNamespace(changed=changed.set)
    app.renderer.group = SimpleNamespace(block=block, printed=True, calls=[{"result": None}])

    wait_calls: list[float | None] = []
    orig_wait = app._follow_wake.wait

    def spy_wait(timeout=None):
        wait_calls.append(timeout)
        return orig_wait(timeout=timeout)

    app._follow_wake.wait = spy_wait  # type: ignore[method-assign]
    t = threading.Thread(target=app.follow_output, daemon=True)
    t.start()
    try:
        # Folded & no tool_file -> blocks indefinitely (timeout=None), zero polling.
        wait_until(lambda: len(wait_calls) >= 1, timeout=1, what="follow idle wait")
        assert wait_calls[0] is None
        time.sleep(0.15)
        assert len(wait_calls) == 1 and not changed.is_set()

        # Setting tool_file while still folded keeps blocking (no wasted follow_output polling).
        app.renderer.group = None
        app.renderer("tool_start", {"name": "bash", "args": {"command": "echo hi"}, "output": str(tmp_path / "o")})
        wait_until(lambda: len(wait_calls) >= 2, timeout=1)
        assert wait_calls[-1] is None and not changed.is_set()

        # Expanding triggers immediate wake, refreshes the block, and switches to 0.5s polling.
        app.renderer.group = SimpleNamespace(block=block, printed=True, calls=[{"result": None}])
        app.renderer.expanded = True
        app._follow_wake.set()
        wait_until(changed.is_set, timeout=1, what="follow_output block.changed")
        wait_until(lambda: any(x == 0.5 for x in wait_calls), timeout=1, what="active 0.5s follow poll")
    finally:
        app._follow_closed.set()
        app._follow_wake.set()
        t.join(1)
    assert not t.is_alive()


def test_exiting_search_before_typing_pause_wakes_deferred_question(monkeypatch):
    # Regression for Codex review: a question arriving during Ctrl-F search must still open
    # after TYPING_PAUSE when the user exits search before the pause elapses.
    monkeypatch.setattr(tui, "TYPING_PAUSE", 0.3)
    with create_pipe_input() as inp:
        lock = threading.RLock()
        area_box: list[tui.InputArea] = []

        def changed():
            if area_box:
                area_box[0].app.invalidate()
                area_box[0].wake()

        qbox = questions.Questions(lock, changed, lambda text: None)
        screen = _notifying_host(questions=qbox)
        log = tui.ScreenLog()
        log.write("needle in log\n")
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=log, input=inp, output=Sized(80))
        area_box.append(area)
        frames: list[int] = []
        area.app.after_render += lambda app: frames.append(1)
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            inp.send_text("draft")
            wait_until(lambda: area.buffer.text == "draft", timeout=0.5)
            # Enter Ctrl-F search while TYPING_PAUSE is still active.
            inp.send_text("\x06")
            wait_until(lambda: area.finding is not None, timeout=0.5, what="enter search")
            # Question arrives while searching; animator must sleep until search ends.
            qbox({"wait": False, "questions": [{"title": "After search", "options": ["OK"]}]}, lambda: None)
            time.sleep(0.08)
            assert area.question is None
            # Exit search via Esc before TYPING_PAUSE expires; end_find must wake the animator.
            inp.send_text("\x1b")
            wait_until(lambda: area.finding is None, timeout=0.5, what="exit search")
            assert area.question is None, "exited search too late to exercise the end_find wake path"
            wait_until(lambda: area.question is not None, timeout=1.0, what="question opens after exiting search")
            assert area.question["questions"][0]["title"] == "After search"
        finally:
            _exit_app(area)
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_closing_question_before_typing_pause_wakes_next_pending_question(monkeypatch):
    monkeypatch.setattr(tui, "TYPING_PAUSE", 0.25)
    with create_pipe_input() as inp:
        lock = threading.RLock()
        area_box: list[tui.InputArea] = []

        def changed():
            if area_box:
                area_box[0].app.invalidate()
                area_box[0].wake()

        qbox = questions.Questions(lock, changed, lambda text: None)
        screen = _notifying_host(questions=qbox)
        area = tui.InputArea(screen, commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                             log=tui.ScreenLog(), input=inp, output=Sized(80))
        area_box.append(area)
        frames: list[int] = []
        area.app.after_render += lambda app: frames.append(1)
        runner = threading.Thread(target=area.read, daemon=True)
        runner.start()
        try:
            wait_until(lambda: len(frames) >= 1, timeout=3)
            qbox({"wait": False, "questions": [{"title": "First", "options": ["A"]}]}, lambda: None)
            wait_until(lambda: area.question is not None and area.question["questions"][0]["title"] == "First",
                       timeout=1.0, what="first question opens")
            qbox({"wait": False, "append": True, "questions": [{"title": "Second", "options": ["B"]}]}, lambda: None)
            # Simulate a recent draft edit and answer/close First so Second must wait for TYPING_PAUSE then open.
            first_id = area.question["id"]
            area.typed_at = time.monotonic()
            qbox.answer(first_id, ["A"])
            wait_until(lambda: area.question is not None and area.question["questions"][0]["title"] == "Second",
                       timeout=1.0, what="second question opens after first closes")
        finally:
            _exit_app(area)
            runner.join(2)
            area.close()
            area._animate_thread.join(1)
        assert not runner.is_alive() and not area._animate_thread.is_alive()


def test_unblock_wake_policy_is_obeyed_by_end_find(monkeypatch):
    # Break unblock_wake in-test to confirm end_find delegates the wake decision to the Bend policy.
    with create_pipe_input() as inp:
        qbox = SimpleNamespace(snapshot=lambda: [{"id": "q1", "questions": [{"title": "T"}]}])
        area = tui.InputArea(_notifying_host(questions=qbox), commands={}, files=None, history=InMemoryHistory(),
                             style=style.pt_style(DARK), log=tui.ScreenLog(), input=inp, output=Sized(80))
        wakes: list[int] = []
        monkeypatch.setattr(area, "wake", lambda: wakes.append(1))
        try:
            area.finding = "typing"
            monkeypatch.setattr(tui_redraw_policy, "unblock_wake", lambda u, p: False)
            area.end_find()
            assert wakes == []

            area.finding = "typing"
            monkeypatch.setattr(tui_redraw_policy, "unblock_wake", lambda u, p: u and p)
            area.end_find()
            assert wakes == [1]

            # _close_question() delegates to unblock_wake the same way when a question closes.
            area.question = {"id": "q1", "questions": [{"title": "T"}]}
            area._close_question()
            assert wakes == [1, 1]
        finally:
            area.close()
            area._animate_thread.join(1)


def test_follow_output_bare_object_fallback_can_wake_and_close():
    # Even on object.__new__(Interactive), follow_output stores fallback Events on self so it can be closed.
    bare = object.__new__(ui.Interactive)
    bare.renderer = SimpleNamespace(expanded=False, tool_file=None, group=None)
    t = threading.Thread(target=bare.follow_output, daemon=True)
    t.start()
    try:
        wait_until(lambda: hasattr(bare, "_follow_closed") and hasattr(bare, "_follow_wake"), timeout=1)
        bare._follow_closed.set()
        bare._follow_wake.set()
        t.join(1)
    finally:
        if hasattr(bare, "_follow_closed"):
            bare._follow_closed.set()
        if hasattr(bare, "_follow_wake"):
            bare._follow_wake.set()
        t.join(1)
    assert not t.is_alive()
