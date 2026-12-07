"""Unit tests for bark-axi transport connection construction."""

from __future__ import annotations

import http.client
import time

import pytest

from bark_axi import transport
from bark_axi.contracts import ServerEndpoint


@pytest.mark.parametrize(("scheme", "default_port"), [("http", 80), ("https", 443)])
def test_connect_brackets_default_port_ipv6_host(
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
    default_port: int,
) -> None:
    def fake_connect(self: http.client.HTTPConnection) -> None:
        return None

    monkeypatch.setattr(http.client.HTTPConnection, "connect", fake_connect)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", fake_connect)
    endpoint = ServerEndpoint(
        url=f"{scheme}://[::1]",
        scheme=scheme,
        host="::1",
        port=None,
        base_path="",
        is_loopback=True,
        source="config",
    )

    conn = transport._connect(endpoint, time.monotonic() + 5.0)
    try:
        assert conn.host == "::1"
        assert conn.port == default_port
    finally:
        conn.close()
