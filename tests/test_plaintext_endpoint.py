"""Saving a plain http endpoint: loopback, or an explicit allowance. Nothing else."""
from __future__ import annotations

import pytest

from freehand.runtime import plaintext


@pytest.fixture()
def allow(monkeypatch):
    def set_allowance(value: str):
        monkeypatch.setenv("FREEHAND_ALLOW_PLAINTEXT_ENDPOINTS", value)
    return set_allowance


def test_the_default_is_unchanged(allow):
    """No allowance means the feature is not in use: plain http behaves exactly as it did before this existed."""
    allow("")
    assert plaintext.allowed_endpoint("http://127.0.0.1:8124/v1")
    assert plaintext.allowed_endpoint("https://example.invalid/v1") is False   # not http; Settings' own rule
    assert plaintext.allowed_endpoint("http://lan-host.invalid:8791/v1") is False
    assert plaintext.allowed_endpoint("http://192.168.2.99:8791/v1") is False


def test_an_exact_hostname_is_allowed_and_only_that_hostname(allow):
    allow("towpig")
    assert plaintext.allowed_endpoint("http://towpig:8791/v1")
    assert not plaintext.allowed_endpoint("http://TOWPIG:8791/v1") is False    # compared case-insensitively
    assert not plaintext.allowed_endpoint("http://other-host.invalid:8791/v1")


def test_a_cidr_entry_covers_literal_addresses(allow):
    allow("192.168.0.0/16")
    assert plaintext.allowed_endpoint("http://192.168.2.99:8791/v1")
    assert not plaintext.allowed_endpoint("http://192.168.2.100/v1") is False
    assert not plaintext.allowed_endpoint("http://8.8.8.8/v1")
    assert not plaintext.allowed_endpoint("http://10.0.0.1/v1")


def test_nothing_is_resolved(allow):
    """Saving a setting must not depend on DNS: an exact entry needs no lookup, and an address needs none either."""
    allow("towpig,192.168.0.0/16")

    def refuse(*args, **kwargs):
        raise AssertionError("saving an endpoint must not resolve anything")

    import socket
    original = socket.getaddrinfo
    socket.getaddrinfo = refuse
    try:
        assert plaintext.allowed_endpoint("http://towpig:8791/v1")
        assert plaintext.allowed_endpoint("http://192.168.2.99:8791/v1")
        # a hostname with no exact entry is refused without a lookup rather than resolved and denied
        assert not plaintext.allowed_endpoint("http://lan-host.invalid:8791/v1")
    finally:
        socket.getaddrinfo = original


def test_credentials_in_the_host_are_refused(allow):
    """The check reads .hostname while the connection uses the netloc, so `evil.invalid\\@allowed` parses as host
    "allowed" while the wire would use more. A provider URL with credentials in it is never legitimate."""
    allow("h")
    assert not plaintext.allowed_endpoint("http://u:p@h/v1")
    assert not plaintext.allowed_endpoint("http://evil.invalid\\@allowed/v1")


def test_a_refusal_names_the_host_and_never_the_url(allow):
    """This text reaches the call trace, and a hand-configured endpoint can carry a key in path or query."""
    allow("192.168.0.0/16")
    reason = plaintext.problem("http://user:hunter2@public.invalid:8791/v1?key=abc")
    assert reason is not None
    assert "hunter2" not in reason and "key=abc" not in reason and "public.invalid" in reason
