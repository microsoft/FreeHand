"""Policy-block diagnosis: each guard condition names its cause, and the local guard is not blamed on GitHub."""
from __future__ import annotations

import pytest

from freehand import copilot_bridge, session
from freehand.runtime import copilot
from freehand.runtime import agent as runtime


def test_policy_block_messages_name_the_reason():
    """Each guard condition reports its own cause; managed keys are named but their values are never shown."""
    cases = [
        (None, "no policy snapshot"),
        ({}, "no policy snapshot"),
        ({"failClosed": True}, "fail-closed"),
        ({"failClosed": False, "managedKeys": ["permissions"]}, "permissions"),
        ({"failClosed": False, "managedKeys": ["sandbox", "model"]}, "sandbox, model"),
        ({"failClosed": False, "bypassPermissionsDisabled": True}, "permission bypass"),
        ({"failClosed": False, "policyHelperFailure": True}, "policy helper"),
        ({"failClosed": False, "sandboxEnabledByUndeterminedPolicy": True}, "sandbox policy"),
    ]
    for snapshot, expected in cases:
        with pytest.raises(copilot.CopilotError) as err:
            copilot_bridge.check_policy(snapshot)
        assert "Local policy guard" in str(err.value), (snapshot, str(err.value))
        assert expected in str(err.value), (snapshot, str(err.value))
        assert err.value.status == 403
    # A managed-key listing shows names only; an entry shaped like a credential value is never repeated.
    with pytest.raises(copilot.CopilotError) as err:
        copilot_bridge.check_policy({"failClosed": False, "managedKeys": ["ghp_" + "x" * 20]})
    assert "x" * 20 not in str(err.value) and "<redacted>" in str(err.value)


def test_local_policy_guard_is_not_blamed_on_github(tmp_path):
    """The local guard's 403 is rendered as a local rejection, without the upstream-host prefix."""
    a = runtime.Agent(session.create(tmp_path, interactive=False, overrides={"provider": "copilot"}))
    a.start()
    text = a.failure_text(runtime.ModelError(403, f"Local policy guard: fail-closed policy. "
                                              f"{copilot_bridge.POLICY_NOTE}"))
    assert "api.githubcopilot.com" not in text
    assert "local policy guard" in text.lower() and "fail-closed" in text
    # An upstream 403 with the same status keeps the existing wording.
    upstream = a.failure_text(runtime.ModelError(403, "missing scope"))
    assert "api.githubcopilot.com refused the request" in upstream
