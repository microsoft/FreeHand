"""The OpenCode service preset: login, check and the web tiles all derive from it."""
from __future__ import annotations

from freehand import session
from freehand.cli import KEY_SERVICES
from freehand.runtime import providers


def test_preset_points_at_the_generic_inference_endpoint():
    preset = session.SERVICES["opencode"]
    assert preset["provider"] == providers.CHAT and preset["api_key_env"] == "OPENCODE_API_KEY"
    assert preset["api_base"] == "https://opencode.ai/inference/openai/v1"
    assert session.service_places("opencode") == {}                     # nothing for the person to fill in
    assert session.service_settings("opencode") == {"api_base": preset["api_base"],
                                                    "api_key_env": "OPENCODE_API_KEY"}
    assert session.service_of(providers.CHAT, preset["api_base"]) == "opencode"


def test_login_check_choices_know_the_service():
    assert KEY_SERVICES["opencode"] == ("OpenCode", providers.CHAT, "OPENCODE_API_KEY")
