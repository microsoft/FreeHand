"""Gateway listings supply endpoint-specific estimates, not a global price table."""
import os

import pytest

from freehand import cli, session, ui
from freehand.runtime import auth
from freehand.runtime.agent import Agent, gateway_price_path

BASE = "https://example.invalid/v1"
MODEL = "fixture/custom"
PRICE = {"input_usd_per_1m": 2, "output_usd_per_1m": 10,
         "cache_read_usd_per_1m": 0.1, "cache_write_usd_per_1m": 2.5}


@pytest.fixture
def listing(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    session.write_settings({"provider": "openai-chat", "api_base": BASE, "model": MODEL})
    rows = [{"id": MODEL, "llm_hub_price": PRICE.copy()}, {"id": "dynamic"}]
    monkeypatch.setattr(auth, "get_json", lambda *args, **kwargs: {"data": rows})
    return rows


def test_prices_are_opt_in_on_stdout(listing, capsys):
    assert cli.main(["models"]) == 0
    assert capsys.readouterr().out == f"{MODEL}\ndynamic\n"
    assert cli.main(["models", "--prices"]) == 0
    assert capsys.readouterr().out == f"{MODEL}  $2 in / $10 out per 1M\ndynamic\n"


def test_gateway_rates_and_explicit_override(listing, tmp_path):
    listing[0]["llm_hub_price"]["long_context"] = {**PRICE, "threshold_tokens": 100, "input_usd_per_1m": 4}
    session.priced_models(None, BASE)
    agent = Agent(tmp_path)
    agent.cfg = {"model": MODEL, "gateway": {"api_base": BASE + "/"}}
    assert agent._rates(100)["input"] == 2e-6
    assert agent._rates(101)["input"] == 4e-6
    assert agent._rates(100)["cached_input"] == pytest.approx(1e-7)
    assert agent._rates(100)["cache_write"] == 2.5e-6
    agent.cfg["pricing_per_token"] = {"input": 1e-6, "output": 3e-6}
    assert agent._rates(101)["input"] == 1e-6
    assert session.price_labels(agent.cfg, [MODEL])[MODEL] == "$1 in / $3 out per 1M"


def test_endpoint_scope_expiry_and_removal(listing):
    cfg = {"api_base": BASE}
    session.priced_models(None, BASE)
    assert session.price_labels(cfg, [MODEL])
    assert not session.price_labels({"api_base": BASE + "-other"}, [MODEL])
    os.utime(gateway_price_path(BASE), (1, 1))
    assert not session.price_labels(cfg, [MODEL])
    session.priced_models(None, BASE)
    listing[0].pop("llm_hub_price")
    session.priced_models(None, BASE)
    assert not session.price_labels(cfg, [MODEL])


@pytest.mark.parametrize("bad", [None, True, -1, "2", float("nan"), float("inf")])
def test_bad_rates_do_not_hide_models_or_imply_free(listing, bad):
    listing[0]["llm_hub_price"]["input_usd_per_1m"] = bad
    listing[1]["llm_hub_price"] = {**PRICE, "long_context": {**PRICE, "threshold_tokens": -1}}
    assert len(session.priced_models(None, BASE)) == 2
    assert not session.price_labels({"api_base": BASE}, [MODEL, "dynamic"])


def test_missing_cache_rates_are_not_derived_from_input():
    rates = session.listed_rates({"input_usd_per_1m": 2, "output_usd_per_1m": 10})
    assert rates == {"input": 2e-6, "output": 1e-5}
    assert session.listed_rates({**PRICE, "cache_read_usd_per_1m": "x"}) is None


def test_unlisted_cache_rate_is_not_free_and_running_session_keeps_rates(listing, tmp_path):
    del listing[0]["llm_hub_price"]["cache_read_usd_per_1m"]
    session.priced_models(None, BASE)
    agent = Agent(tmp_path)
    agent.cfg = {"model": MODEL, "gateway": {"api_base": BASE}}
    assert agent._rates(100)["cached_input"] == 2e-6
    os.utime(gateway_price_path(BASE), (1, 1))
    assert agent._rates(100)["cached_input"] == 2e-6


def test_picker_prefers_the_listed_rate(listing):
    session.priced_models(None, BASE)
    listed = session.gateway_prices({"api_base": BASE})
    assert ui.standard_prices([MODEL, "dynamic"], listed) == {MODEL: ["$2", "$0.1", "$2.5", "$10"]}
