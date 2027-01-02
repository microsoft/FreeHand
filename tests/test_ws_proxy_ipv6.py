"""An HTTP CONNECT target brackets IPv6 literals before appending the port."""
from __future__ import annotations

import io

import pytest

from freehand.runtime import wsclient


@pytest.mark.parametrize("host, authority", [("2001:db8::1", "[2001:db8::1]:443"),
                                            ("api.example.test", "api.example.test:443")])
def test_proxy_connect_uses_an_unambiguous_authority(monkeypatch, host, authority):
    class ProxySocket:
        def __init__(self):
            self.response = io.BytesIO(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.sent = b""

        def sendall(self, data):
            self.sent += data

        def recv(self, n):
            return self.response.read(n)

    sock = ProxySocket()
    monkeypatch.setattr(wsclient, "_proxy_for", lambda *args: "http://proxy.example.test:8080")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *args, **kwargs: sock)
    assert wsclient._connect(host, 443, "wss", 1) is sock
    assert sock.sent.decode().splitlines()[:2] == [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}"]


@pytest.mark.parametrize("content_length", ["12, 12", "abc", "-1"])
def test_rejected_handshake_ignores_malformed_content_length(monkeypatch, content_length):
    class RejectedSocket:
        def __init__(self):
            self.response = io.BytesIO(
                f"HTTP/1.1 403 Forbidden\r\nContent-Length: {content_length}\r\n\r\nws forbidden".encode()
            )
            self.closed = False

        def sendall(self, data):
            pass

        def recv(self, n):
            return self.response.read(n)

        def settimeout(self, timeout):
            pass

        def shutdown(self, how):
            pass

        def close(self):
            self.closed = True

    sock = RejectedSocket()
    monkeypatch.setattr(wsclient, "_connect", lambda *args, **kwargs: sock)
    with pytest.raises(wsclient.HandshakeError) as failed:
        wsclient.WebSocket("ws://example.test/socket", {}, timeout=1)
    assert failed.value.status == 403
    assert failed.value.body == "ws forbidden"
    assert sock.closed
@pytest.mark.parametrize('proxy', [False, True])
@pytest.mark.parametrize('initial', [wsclient.ssl.TLSVersion.MINIMUM_SUPPORTED, wsclient.ssl.TLSVersion.TLSv1_2,
                                     wsclient.ssl.TLSVersion.TLSv1_3])
def test_proxy_and_service_enforce_a_tls_floor(monkeypatch, proxy, initial):
    class Wrapped(Exception):
        pass

    class Context:
        minimum_version = initial

        def wrap_socket(self, sock, server_hostname):
            assert 'minimum_version' in vars(self)  # Each new context gets an explicit policy before the handshake.
            assert self.minimum_version == max(initial, wsclient.ssl.TLSVersion.TLSv1_2)
            assert server_hostname == ('proxy.example' if proxy else 'service.example')
            raise Wrapped

    monkeypatch.setattr(wsclient.ssl, 'create_default_context', Context)
    monkeypatch.setattr(wsclient, 'connect_tcp', lambda *args, **kw: object())
    monkeypatch.setattr(wsclient, '_proxy_for', lambda *args: 'https://proxy.example' if proxy else None)
    with pytest.raises(Wrapped):
        wsclient.WebSocket('wss://service.example/', {})
