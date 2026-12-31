"""Keep editor suggestions in sync with user settings, not the session-only runtime configuration."""
import json
import re
from pathlib import Path

from freehand import server, session, tui


DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_editor_schema_covers_user_and_connection_settings():
    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    options = schema["properties"]
    assert set(session.USER_SETTINGS) <= options.keys()
    for preset in session.SERVICES.values():
        assert preset["provider"] in options["provider"]["enum"]
        assert preset.get("auth", "api_key") in options["auth"]["enum"]
    connection = options["connections"]["additionalProperties"]["properties"]["config"]
    assert set(session.CONNECTION_SETTINGS) == connection["properties"].keys()
    for key, definition in connection["properties"].items():
        assert definition == {"$ref": f"#/properties/{key}"}


def test_gateway_model_providers_schema():
    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    rules = schema["properties"]["gateway"]["properties"]["model_providers"]
    assert set(rules["additionalProperties"]["enum"]) == {"openai-chat", "openai-responses", "anthropic"}
    pattern = rules["propertyNames"]["pattern"]
    for key in ("*", "team-*", "custom", "team/model-1"):
        assert re.fullmatch(pattern, key)
    for key in (" a", "a ", "a*b", "a**"):
        assert not re.fullmatch(pattern, key)


def test_documented_sidebar_settings_match_the_editor_and_server():
    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    reference = (DOCS / "config.md").read_text(encoding="utf-8")
    section = reference.split("### Editor completion and validation", 1)[1]
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    assert example["$schema"] == schema["$id"]
    limits = schema["properties"]["web_sidebar_limits"]["properties"]
    assert limits.keys() == example["web_sidebar_limits"].keys()
    assert server.sidebar_limits(example["web_sidebar_limits"]) == example["web_sidebar_limits"]
    for item in limits.values():
        assert item["type"] == "integer"
        assert (item["minimum"], item["default"], item["maximum"]) == (1, 8, server.MAX_LISTED)


def test_bash_timeout_schema_matches_runtime_bounds():
    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    timeout = schema["properties"]["bash_timeout_s"]
    assert timeout["minimum"] == 1
    assert timeout["maximum"] == 86400


def test_request_headers_schema_matches_runtime_validation():
    from freehand.runtime import providers

    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    definition = schema["properties"]["request_headers"]
    assert definition["maxProperties"] == providers.MAX_REQUEST_HEADERS
    assert definition["propertyNames"]["maxLength"] == providers.MAX_HEADER_NAME
    assert definition["additionalProperties"]["maxLength"] == providers.MAX_HEADER_VALUE
    name = re.compile(definition["propertyNames"]["pattern"])
    value = re.compile(definition["additionalProperties"]["pattern"])
    for header in ("X-Project", "CommandCode-Session-Id", "x-opencode-session", "User-Agent", "X-Empty"):
        assert name.fullmatch(header)
    for bad_name in ("Bad Name", "X:Name", "X-Test\r\n", "café", ""):
        assert not name.fullmatch(bad_name)
    for header_value in ("frontend", "{session_id}", "${NAME}", "a\tb", ""):
        assert value.fullmatch(header_value)
    for bad_value in ("line1\r\nline2", "null\x00", "café", "del\x7f"):
        assert not value.fullmatch(bad_value)


def test_editor_schema_takes_the_answer_keys_the_terminal_takes():
    schema = json.loads((DOCS / "config.schema.json").read_text(encoding="utf-8"))
    answer = schema["properties"]["keys"]["properties"]["answer"]
    assert tui.parse_key(answer["default"]) == tui.ANSWER_KEY
    names = [f"f{n}" for n in range(0, 26)] + [f"{ctrl}{sep}{chr(letter)}" for ctrl in ("ctrl", "Control", "c")
                                               for sep in "-+" for letter in range(ord("a"), ord("z") + 1)]
    for name in names + ["F4", "Ctrl+Y", "enter", "a", "ctrl-shift-a", "f"]:
        assert bool(re.search(answer["pattern"], name)) == (tui.parse_key(name) is not None), name
