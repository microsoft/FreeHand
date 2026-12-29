"""Hardening found by code scanning: exact provider host matching, a TLS 1.2 floor for WebSockets, linear-time
digit stripping in model icons, and only minted preview grants in the CSP header."""
from __future__ import annotations

import ssl
import time

import pytest

from freehand import html_preview, modelicons
from freehand.runtime import providers, wsclient


@pytest.mark.parametrize("host, domains, on", [
    ("openrouter.ai", ("openrouter.ai",), True),
    ("api.deepseek.com", ("deepseek.com",), True),
    ("dashscope-intl.aliyuncs.com", ("aliyuncs.com",), True),
    ("generativelanguage.googleapis.com", ("generativelanguage.googleapis.com",), True),
    ("api.z.ai", ("bigmodel.cn", "z.ai"), True),
    # look-alikes a substring or bare suffix test would take for the real service
    ("notdeepseek.com", ("deepseek.com",), False),
    ("openrouter.ai.example.com", ("openrouter.ai",), False),
    ("evilopenrouter.ai", ("openrouter.ai",), False),
    ("generativelanguage.googleapis.com.example.net", ("generativelanguage.googleapis.com",), False),
    ("fooz.ai", ("z.ai",), False),
    ("", ("groq.com",), False),
])
def test_provider_host_matches_the_domain_or_a_subdomain_only(host, domains, on):
    assert providers._on(host, *domains) is on


def test_lookalike_hosts_get_no_provider_specific_fields():
    # a look-alike of a known service is treated as a generic compatible server
    assert providers._chat_effort("high", "openrouter.ai.example.com", "my-model") == {}
    assert providers._chat_effort("high", "openrouter.ai", "my-model") == {"reasoning": {"effort": "high"}}
    assert providers._chat_effort("high", "notgroq.com", "gpt-oss-120b") == {}
    assert providers._chat_effort("high", "api.groq.com", "gpt-oss-120b") == {"reasoning_effort": "high"}
    assert providers._chat_sends_reasoning("auto", "notdeepseek.com", "my-model", []) == (False, False)
    assert providers._chat_sends_reasoning("auto", "api.deepseek.com", "my-model", []) == (True, True)


def test_websocket_tls_refuses_versions_below_1_2():
    ctx = wsclient._tls_context()
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


@pytest.mark.parametrize("word, stripped", [("qwen3", "qwen"), ("gpt", "gpt"), ("2025", "")])
def test_model_icon_digit_stripping_is_linear(word, stripped):
    assert word.rstrip("0123456789") == stripped
    data = {"icons": ["qwen", "qwen-color"], "heads": ["qwen"]}
    long = "qwen3-" + "0" * 50_000 + "x"
    t = time.perf_counter()
    modelicons.icon_for(long, data)
    assert time.perf_counter() - t < 2


def test_preview_csp_only_names_a_minted_grant():
    sent: dict[str, str] = {}
    handler = object.__new__(html_preview.PreviewHandler)
    handler.server = type("S", (), {"server_port": 4321})()
    handler.send_response = lambda status: None
    handler.send_header = lambda k, v: sent.__setitem__(k, v)
    handler.end_headers = lambda: None
    handler.wfile = type("W", (), {"write": lambda self, b: None})()
    handler.respond(200, b"", grant="Ab_9-x")
    assert "http://127.0.0.1:4321/Ab_9-x/" in sent["Content-Security-Policy"]
    for bad in ("a b", "x\r\nSet-Cookie: y", "a;b", "a/b"):
        sent.clear()
        handler.respond(200, b"", grant=bad)
        csp = sent["Content-Security-Policy"]
        assert "127.0.0.1" not in csp and "'none'" in csp

