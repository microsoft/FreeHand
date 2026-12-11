"""Generation speed: the last model call's tok/s, the session average, and their surfaces.

Rates count all output tokens over the call's latency, reasoning included; narrowing drops the speed together
with the cost, never the cost alone; nothing the model sees ever mentions the speed.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from prompt_toolkit.data_structures import Size
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from fakes import load_runtime
from freehand import session, style, tui, ui
from freehand.control import Controller

DARK = style.PALETTES["dark"]


class Sized(DummyOutput):
    def __init__(self, columns: int, rows: int = 40) -> None:
        self.columns, self.rows = columns, rows

    def get_size(self) -> Size:
        return Size(rows=self.rows, columns=self.columns)


def make_agent(tmp_path):
    mod = load_runtime(tmp_path / "s")
    return mod.Agent(tmp_path / "s")


def footer_text(columns):
    area = tui.InputArea(host=SimpleNamespace(busy=False, palette=DARK, activity=lambda: [],
                                              footer_parts=lambda: ("m · high", 0.42, "≈$1.23 · 50 tok/s")),
                         commands={}, files=None, history=InMemoryHistory(), style=style.pt_style(DARK),
                         input=create_pipe_input().__enter__(), output=Sized(columns))
    return "".join(t for _, t in area._footer())


def test_no_rate_before_any_model_call(tmp_path):
    agent = make_agent(tmp_path)
    assert ui.tps_text(agent.meta) == "" and ui.avg_tps_text(agent.meta) == ""
    assert "tok/s" not in ui.status_text(agent) and "tok/s" not in ui.footer_parts(agent)[1]
    assert "tok/s" not in agent.status_line()                       # the model never sees the speed


def test_last_call_rate_shown_in_status_footer_and_state(tmp_path):
    agent = make_agent(tmp_path)
    assert agent.meta["last_call_at"] == 0
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200}, "_latency_s": 4.0})
    assert agent.meta["last_call_at"] > 0
    assert ui.tps_text(agent.meta) == "50 tok/s"
    assert "50 tok/s" in ui.status_text(agent) and "50 tok/s" in ui.footer_parts(agent)[1]
    assert "tok/s" not in agent.status_line()


def test_second_call_replaces_the_first(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200}, "_latency_s": 4.0})
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 100}, "_latency_s": 1.0})
    assert ui.tps_text(agent.meta) == "100 tok/s"
    assert "100 tok/s (avg 60 tok/s)" in ui.status_text(agent)


def test_compaction_summary_keeps_the_replys_speed(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200}, "_latency_s": 4.0})
    at = agent.meta["last_call_at"]
    agent._compacting = True
    agent.account({"usage": {"input_tokens": 900, "output_tokens": 30}, "_latency_s": 0.5})
    agent._compacting = False
    assert agent.meta["last_call_at"] == at
    assert ui.tps_text(agent.meta) == "50 tok/s"                         # the summary's 60 tok/s must not leak


def test_zero_latency_and_no_output_never_divide(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 10, "output_tokens": 10}, "_latency_s": 0})
    assert ui.tps_text(agent.meta) == ""
    agent.account({"usage": {"input_tokens": 10, "output_tokens": 0}, "_latency_s": 2.0})
    assert ui.tps_text(agent.meta) == ""


def test_slow_rates_keep_a_decimal(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 10, "output_tokens": 11}, "_latency_s": 2.5})
    assert ui.tps_text(agent.meta) == "4.4 tok/s"


def test_old_sessions_fall_back_to_the_session_average(tmp_path):
    agent = make_agent(tmp_path)
    agent.meta.update(output_tokens=300, model_latency_s=6.0)
    assert ui.tps_text(agent.meta) == "" and ui.avg_tps_text(agent.meta) == "50 tok/s"
    assert "50 tok/s (avg)" in ui.status_text(agent) and "50 tok/s (avg)" in ui.footer_parts(agent)[1]


def test_narrowing_never_keeps_the_speed_without_the_cost():
    for columns in range(40, 130):
        shown = footer_text(columns)
        assert not ("tok/s" in shown and "$" not in shown)


def test_state_exposes_both_rates(tmp_path):
    d = session.create(tmp_path, interactive=True)
    c = Controller(d, Path(session.info(d)["cwd"]))
    assert c.state()["tps"] == "" and c.state()["avg_tps"] == "" and c.state()["tps_at"] == 0
    c.agent.account({"usage": {"input_tokens": 10, "output_tokens": 100}, "_latency_s": 2.0})
    assert c.state()["tps"] == "50 tok/s" and c.state()["avg_tps"] == "50 tok/s"
    assert c.state()["tps_at"] > 0


def test_visible_rate_excludes_reasoning(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200,
                             "output_tokens_details": {"reasoning_tokens": 120}}, "_latency_s": 4.0})
    assert ui.tps_text(agent.meta) == "50 tok/s"
    assert ui.visible_tps_text(agent.meta) == "20 tok/s"
    assert "20 tok/s visible" in ui.status_text(agent)


def test_no_visible_rate_without_reasoning(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200}, "_latency_s": 4.0})
    assert ui.visible_tps_text(agent.meta) == ""


def test_footer_decays_to_the_average_when_stale(tmp_path):
    agent = make_agent(tmp_path)
    agent.account({"usage": {"input_tokens": 100, "output_tokens": 200}, "_latency_s": 4.0})
    assert ui.display_tps(agent.meta) == "50 tok/s"
    agent.meta["last_call_at"] -= 3700
    assert ui.display_tps(agent.meta) == "50 tok/s (avg)"
    assert "1h ago" in ui.status_text(agent)


def test_guards_never_raise_or_go_negative():
    assert ui.fmt_rate(10, 0) == "" and ui.fmt_rate(-5, 2) == ""
    assert ui.fmt_rate("x", 2) == "" and ui.fmt_rate(5, 1) == "5.0 tok/s"
    assert ui.fmt_live(0) == "" and ui.fmt_live(-3) == "" and ui.fmt_live(48.4) == "~48 tok/s"


def test_all_provider_usage_shapes_produce_a_rate(tmp_path):
    """The transports normalize differently; the speed must not depend on which one served the call."""
    from freehand.runtime import providers
    responses_usage = {"input_tokens": 120, "output_tokens": 60,
                       "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 0},
                       "output_tokens_details": {"reasoning_tokens": 0}}
    chat_usage = providers.Chat.usage({"prompt_tokens": 120, "completion_tokens": 60,
                                           "prompt_tokens_details": {"cached_tokens": 20},
                                           "completion_tokens_details": {"reasoning_tokens": 0}})
    anthropic_usage = {"input_tokens": 120, "cache_read_input_tokens": 20, "output_tokens": 60}
    # Anthropic counts arrive flat; fold them into the Responses shape the agent accounts.
    anthropic_usage = {"input_tokens": anthropic_usage["input_tokens"] + anthropic_usage["cache_read_input_tokens"],
                       "output_tokens": anthropic_usage["output_tokens"],
                       "input_tokens_details": {"cached_tokens": anthropic_usage["cache_read_input_tokens"]}}
    for usage in (responses_usage, chat_usage, anthropic_usage):
        agent = make_agent(tmp_path)
        agent.account({"usage": usage, "_latency_s": 3.0})
        assert ui.tps_text(agent.meta) == "20 tok/s"
        assert ui.avg_tps_text(agent.meta) == "20 tok/s"


def test_windowed_rate_covers_only_recent_calls(tmp_path):
    import json
    import time
    log = tmp_path / "log"
    log.mkdir()
    now = time.time()
    rows = [{"kind": "model_call", "turn": 1, "ts": now - 3600, "output_tokens": 1000, "latency_s": 10.0},
            {"kind": "model_call", "turn": 2, "ts": now - 60, "output_tokens": 100, "latency_s": 2.0},
            {"kind": "tool_call", "turn": 2, "ts": now - 30}]
    (log / "journal.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    assert ui.windowed_tps(log, window_s=600, now=now) == "50 tok/s"
    assert ui.windowed_tps(log, window_s=10, now=now) == ""


def test_live_rate_needs_a_second_of_text_and_goes_quiet(tmp_path):
    import time
    agent = make_agent(tmp_path)
    assert agent.live_tps() == 0.0
    agent._req_t0 = time.time() - 10
    agent._on_stream("response.output_text.delta", {"delta": "hello world, this is text"})
    assert agent.live_tps() == 0.0                        # a single instant says nothing yet
    agent._stream_first -= 2
    agent._stream_last = agent._stream_first + 2
    assert agent.live_tps() > 0
    agent._stream_last = time.time() - 6
    assert agent.live_tps() == 0.0                        # quiet for a while: no stale number


def test_status_grid_lists_generation_speed(tmp_path, isolated_home):
    import io
    from prompt_toolkit.output import DummyOutput
    from rich.console import Console
    from freehand import session, ui
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=120))
    app.status()
    assert "Generation speed" not in app.c.file.getvalue()
    app.agent.account({"usage": {"input_tokens": 100, "output_tokens": 200,
                                 "output_tokens_details": {"reasoning_tokens": 40}}, "_latency_s": 4.0})
    app.status()
    out = app.c.file.getvalue()
    assert "Generation speed" in out and "50 tok/s" in out and "40 tok/s visible" in out
