"""Stats and export carry the average generation speed from session metadata."""
from __future__ import annotations

from freehand import stats


def test_report_shows_average_tok_s():
    by: dict[str, stats.Totals] = {}
    t = stats.Totals()
    t.add("s1", "m", 2, 1000, 0, 0, 400, cost=0.01, latency=8.0)
    by["Freehand|m"] = t
    rows = stats.report(by, by_model=False)
    assert rows[0].count("avg tok/s") == 1
    assert "50" in rows[1] and "tok/s" not in rows[1]       # the rate is a plain number in the table


def test_report_without_latency_shows_a_dash():
    t = stats.Totals()
    t.add("s1", "m", 1, 100, 0, 0, 50, cost=0.0)
    rows = stats.report({"Freehand|m": t}, by_model=False)
    assert rows[1].endswith("          -  $0.00")


def test_export_lists_generation_speed(tmp_path, isolated_home):
    from freehand import export, session
    d = session.create(tmp_path, interactive=True)
    import json
    import time
    meta_path = d / ".state" / "meta.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps({"output_tokens": 200, "model_latency_s": 4.0, "last_output_tokens": 200,
                                      "last_latency_s": 4.0, "last_call_at": time.time(), "cost_known": True}))
    html = export.export_html(d)
    assert "Generation speed" in html and "50 tok/s" in html
