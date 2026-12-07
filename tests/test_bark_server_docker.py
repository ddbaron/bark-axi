"""Optional integration test against a real local finab/bark-server Docker container.

Opt-in via ``BARK_AXI_DOCKER_TEST=1 pytest -m integration``. Never uses a real
device key and never delivers a real push notification to APNs.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable

import pytest

from .conftest import decode_toon


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_ping(url: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/ping", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"bark-server at {url} did not become ready in time")


@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("BARK_AXI_DOCKER_TEST") != "1" or shutil.which("docker") is None,
    reason="Set BARK_AXI_DOCKER_TEST=1 with Docker running to run bark-server integration test",
)
def test_local_bark_server_container(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    port = _free_port()
    container_name = f"bark-axi-it-{port}"
    server_url = f"http://127.0.0.1:{port}"
    start = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            container_name,
            "-p",
            f"127.0.0.1:{port}:8080",
            "finab/bark-server",
        ],
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert start.returncode == 0, start.stderr
    try:
        _wait_for_ping(server_url)

        # 1. doctor verifies real GET /ping -> pong without sending any push.
        doc_proc = run_cli(
            "doctor",
            env_overrides={
                "BARK_AXI_SERVER": server_url,
                "BARK_AXI_DEVICE_KEY": "unregistered-test-key",
            },
        )
        assert doc_proc.returncode == 0, doc_proc.stdout
        doc = decode_toon(doc_proc.stdout)
        assert doc["status"] == "ok"
        assert "reachable (pong)" in str(doc["server_reachability"])

        # 2. Encrypted send hits real POST /push; server parses the JSON envelope
        # and returns 400 for the unregistered fake key (no APNs call).
        send_proc = run_cli(
            "send",
            "--title",
            "Integration Check",
            "Hello from bark-axi",
            env_overrides={
                "BARK_AXI_SERVER": server_url,
                "BARK_AXI_DEVICE_KEY": "unregistered-test-key",
                "BARK_AXI_ENCRYPTION_KEY": "1234567890123456",
            },
        )
        assert send_proc.returncode == 1
        assert "unregistered-test-key" not in send_proc.stdout
        assert "1234567890123456" not in send_proc.stdout
        err_doc = decode_toon(send_proc.stdout)
        assert "device key" in str(err_doc["error"]).lower()
    finally:
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, timeout=15)
