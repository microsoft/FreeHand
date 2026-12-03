"""Copilot model checks are bounded and keep Copilot's own error categories (issue #44)."""
from __future__ import annotations

from freehand.runtime import copilot
import test_connections as conn
import test_workbench as wb

client = wb.client


def add_copilot(client):
    return conn.add(client, config={"provider": "copilot"})


def test_not_signed_in_is_unauthorized_and_the_check_is_bounded(client, monkeypatch):
    calls = []

    def invoke(operation, *, notify=None, timeout=300):
        calls.append((operation, timeout))
        raise copilot.CopilotError("Not signed in with GitHub Copilot. Run `freehand login copilot`.", 401)

    monkeypatch.setattr(copilot, "invoke", invoke)
    cid = add_copilot(client)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_unauthorized"
    assert "401" in result["error"]
    assert calls == [("models", 5)], f"the check must be bounded: {calls}"


def test_a_copilot_timeout_is_reported_as_a_timeout(client, monkeypatch):
    def invoke(operation, *, notify=None, timeout=300):
        raise copilot.CopilotError("Copilot timed out; retry or check your connection.", 408)

    monkeypatch.setattr(copilot, "invoke", invoke)
    cid = add_copilot(client)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_timeout"
    assert "timed out" in result["error"]


def test_an_adapter_failure_is_reported_with_its_status(client, monkeypatch):
    def invoke(operation, *, notify=None, timeout=300):
        raise copilot.CopilotError("The Copilot adapter stopped. Check its installation.", 400)

    monkeypatch.setattr(copilot, "invoke", invoke)
    cid = add_copilot(client)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 502 and result["code"] == "discovery_http"
    assert "400" in result["error"]


def test_a_working_copilot_check_lists_models_and_remembers_the_sign_in(client, monkeypatch):
    def invoke(operation, *, notify=None, timeout=300):
        assert operation == "models"
        return {"status": {"authenticated": True, "login": "octocat"},
                "models": [{"slug": "copilot-model", "name": "Copilot Model"}]}

    monkeypatch.setattr(copilot, "invoke", invoke)
    cid = add_copilot(client)
    status, result = wb.post(client, "connection-models", id=cid)
    assert status == 200 and result["models"] == ["copilot-model"]
    assert copilot.cached_status() == {"authenticated": True, "login": "octocat"}
