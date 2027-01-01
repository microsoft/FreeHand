"""Plain HTTP is allowed for a model server on the person's own network, never for a public host."""
from __future__ import annotations

import pytest

from freehand.workbench import WorkbenchError, endpoint


@pytest.mark.parametrize("url", [
    "http://localhost:11434/v1",
    "http://127.0.0.1:1234/v1",
    "http://192.168.1.100:8080/v1",
    "http://10.0.0.5/v1",
    "http://172.16.4.4:8000/v1",
    "http://169.254.10.20/v1",
    "http://myserver:8080/v1",
    "http://model.local/v1",
    "http://[fd00::1]:8080/v1",
])
def test_a_server_on_the_persons_own_network_may_use_plain_http(url):
    assert endpoint(url) == url


@pytest.mark.parametrize("url", [
    "http://api.example.com/v1",
    "http://8.8.8.8/v1",
    "http://134744072/v1",
    "http://0x08080808/v1",
    "http://[2001:4860:4860::8888]/v1",
])
def test_plain_http_to_a_public_host_is_refused(url):
    with pytest.raises(WorkbenchError, match="HTTPS"):
        endpoint(url)


def test_https_is_unchanged_and_a_trailing_slash_is_still_trimmed():
    assert endpoint("https://api.example.com/v1/") == "https://api.example.com/v1"
    assert endpoint("HTTPS://api.example.com/v1") == "HTTPS://api.example.com/v1"
