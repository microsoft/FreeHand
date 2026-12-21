"""DeepSeek's peak hours: the UTC windows, Chinese public holidays, and the prices that follow them."""
from __future__ import annotations

import datetime
import json

import pytest

from fakes import load_runtime
from freehand import stats

UTC = datetime.timezone.utc


def at(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp()


def usage(inp: int = 1_000_000, cached: int = 0, written: int = 0, out: int = 1_000_000) -> dict:
    return {"input_tokens": inp, "output_tokens": out,
            "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
            "output_tokens_details": {"reasoning_tokens": 0}}


def test_peak_hours_are_utc_weekdays_with_chinese_holidays_off(tmp_path):
    mod = load_runtime(tmp_path / "s")
    monday = (2026, 12, 7)
    assert mod.peak_active("deepseek", at(*monday, 0, 59)) is False
    assert mod.peak_active("deepseek", at(*monday, 1, 0)) is True
    assert mod.peak_active("deepseek", at(*monday, 3, 59)) is True
    assert mod.peak_active("deepseek", at(*monday, 4, 0)) is False
    assert mod.peak_active("deepseek", at(*monday, 5, 59)) is False
    assert mod.peak_active("deepseek", at(*monday, 6, 0)) is True
    assert mod.peak_active("deepseek", at(*monday, 9, 59)) is True
    assert mod.peak_active("deepseek", at(*monday, 10, 0)) is False
    assert mod.peak_active("deepseek", at(2026, 12, 5, 2, 0)) is False       # Saturday
    assert mod.peak_active("deepseek", at(2026, 10, 1, 2, 0)) is False       # National Day, a Thursday
    assert mod.peak_active("deepseek", at(2027, 2, 8, 2, 0)) is False        # Spring Festival


def test_peak_status_names_the_next_change_in_local_time(tmp_path):
    mod = load_runtime(tmp_path / "s")
    peak = mod.peak_status("deepseek-flash", at(2026, 12, 7, 2))
    assert peak["active"] is True and peak["change_at"] == at(2026, 12, 7, 4)
    assert peak["windows"] == [[60, 240], [360, 600]]
    assert peak["label"].startswith("Peak until ") and len(peak["local_windows"]) == 2
    off = mod.peak_status("gw-deepseek-flash", at(2026, 12, 7, 12))
    assert off["active"] is False and off["change_at"] == at(2026, 12, 8, 1)
    assert off["label"].startswith("Off-peak until ")
    assert mod.peak_status("gpt-6-astra", at(2026, 12, 7, 2)) is None


def test_a_call_is_priced_at_the_rate_of_the_hour_it_started(tmp_path):
    mod = load_runtime(tmp_path / "s")
    agent = mod.Agent(tmp_path / "s")
    agent.cfg.update(model="deepseek-flash", pricing_per_token=None)
    agent.account({"usage": usage(), "_started_at": at(2026, 12, 7, 2), "_latency_s": 1.0})
    assert agent.meta["cost_usd"] == pytest.approx(1.50)           # 0.30 input + 1.20 output per million
    agent.account({"usage": usage(), "_started_at": at(2026, 12, 7, 12), "_latency_s": 1.0})
    assert agent.meta["cost_usd"] == pytest.approx(2.25)           # plus 0.15 input + 0.60 output
    assert agent.meta["peak_calls"] == 1 and agent.meta["off_peak_calls"] == 1


def test_an_old_session_is_repriced_from_the_time_of_each_journaled_call(tmp_path):
    folder = tmp_path / "s"
    (folder / "log").mkdir(parents=True)
    rows = [{"ts": at(2026, 12, 7, 2), "kind": "model_call", "request_model": "deepseek-flash",
             "input_tokens": 1_000_000, "cached_tokens": 0, "cache_write_tokens": 0,
             "output_tokens": 1_000_000, "cost_usd": None},
            {"ts": at(2026, 12, 7, 12), "kind": "model_call", "request_model": "deepseek-flash",
             "input_tokens": 1_000_000, "cached_tokens": 0, "cache_write_tokens": 0,
             "output_tokens": 1_000_000, "cost_usd": None}]
    (folder / "log" / "journal.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    meta = {"cost_known": False, "input_tokens": 2_000_000, "cached_tokens": 0, "output_tokens": 2_000_000}
    cost, known = stats.session_cost(meta, "deepseek-flash", folder)
    assert known is True and cost == pytest.approx(2.25)
    # without a journal the fallback assumes off-peak, never peak
    cost, known = stats.session_cost(meta, "deepseek-flash")
    assert known is True and cost == pytest.approx(1.50)


def test_the_session_statistics_use_the_journal_for_an_old_session(tmp_path):
    from freehand import ui
    folder = tmp_path / "s"
    (folder / "log").mkdir(parents=True)
    rows = [{"ts": at(2026, 12, 7, 2), "kind": "model_call", "request_model": "deepseek-flash",
             "input_tokens": 1_000_000, "cached_tokens": 0, "cache_write_tokens": 0,
             "output_tokens": 1_000_000, "cost_usd": None}]
    (folder / "log" / "journal.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    agent = load_runtime(folder).Agent(folder)
    agent.cfg["model"] = "deepseek-flash"
    agent.meta.update(input_tokens=1_000_000, output_tokens=1_000_000, cost_usd=0.0, cost_known=False)
    assert ui.usage_stats(agent)["cost_usd"] == pytest.approx(1.50)
    assert ui.peak_state(agent)["windows"] == [[60, 240], [360, 600]]


def test_the_terminal_status_names_the_peak_window(tmp_path):
    from freehand import ui
    agent = load_runtime(tmp_path / "s").Agent(tmp_path / "s")
    agent.cfg.update(model="deepseek-flash", context_window=200_000)
    agent.meta.update(input_tokens=1000, output_tokens=100, cost_usd=0.01, last_context_tokens=100)
    text = ui.status_text(agent)
    assert "Peak until " in text or "Off-peak until " in text


def test_an_unknown_model_still_has_no_price(tmp_path):
    assert stats.pricing_for("no-such-model") is None
    assert stats.estimate_at("no-such-model", 1000, 0, 0, 100) is None


def test_another_provider_can_register_its_own_schedule(tmp_path):
    mod = load_runtime(tmp_path / "s")
    mod.PEAK_SCHEDULES["demo"] = {"windows": ((0, 60),), "weekdays": frozenset({6}),
                                  "holidays": frozenset(), "description": "Sundays, UTC"}
    try:
        assert mod.peak_schedule("deepseek-flash") == "deepseek"
        assert mod.peak_active("demo", at(2026, 12, 6, 0, 30)) is True       # Sunday
        assert mod.peak_active("demo", at(2026, 12, 6, 1, 0)) is False
        assert mod.peak_active("demo", at(2026, 12, 7, 0, 30)) is False      # Monday
    finally:
        mod.PEAK_SCHEDULES.pop("demo")
