"""Failed TLS handshakes must release the connection before the HTTP fallback."""
from __future__ import annotations

import ssl
from unittest.mock import Mock

import pytest

from freehand.runtime import wsclient


def test_failed_tls_handshake_closes_the_raw_websocket_connection(monkeypatch):
    raw = Mock()
    context = Mock()
    context.wrap_socket.side_effect = ssl.SSLError("handshake failed")
    monkeypatch.setattr(wsclient, "_connect", lambda *args, **kwargs: raw)
    monkeypatch.setattr(wsclient.ssl, "create_default_context", lambda: context)
    with pytest.raises(ssl.SSLError, match="handshake failed"):
        wsclient.WebSocket("wss://example.test/responses", {})
    raw.close.assert_called_once()


def test_socket_callback_failure_closes_the_wrapped_connection(monkeypatch):
    raw, wrapped = Mock(), Mock()
    context = Mock()
    context.wrap_socket.return_value = wrapped
    monkeypatch.setattr(wsclient, "_connect", lambda *args, **kwargs: raw)
    monkeypatch.setattr(wsclient.ssl, "create_default_context", lambda: context)

    def cancel(sock):
        assert sock is wrapped
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        wsclient.WebSocket("wss://example.test/responses", {}, on_socket=cancel)
    wrapped.close.assert_called_once()
