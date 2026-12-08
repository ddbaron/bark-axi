"""Shared fixtures for offline bark-axi tests with a loopback fake Bark server."""

from __future__ import annotations

import base64
import http.server
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import toon_format
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    body_raw: bytes
    body_json: dict[str, Any] | None


@dataclass
class FakeBarkState:
    requests: list[RecordedRequest] = field(default_factory=list)
    ping_status: int = 200
    ping_body: bytes | None = None
    push_status: int = 200
    push_body: bytes | None = None
    redirect_location: str | None = None
    delay_seconds: float = 0.0
    base_path: str = ""


class FakeBarkServer:
    """Loopback HTTP server that mimics Finb/bark-server at the HTTP boundary."""

    def __init__(self, base_path: str = "") -> None:
        self.state = FakeBarkState(base_path=base_path.rstrip("/"))
        state = self.state

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b""
                parsed_json: dict[str, Any] | None = None
                if raw:
                    try:
                        val = json.loads(raw.decode("utf-8"))
                        if isinstance(val, dict):
                            parsed_json = val
                    except ValueError:
                        parsed_json = None

                state.requests.append(
                    RecordedRequest(
                        method=method,
                        path=self.path,
                        headers={k.lower(): v for k, v in self.headers.items()},
                        body_raw=raw,
                        body_json=parsed_json,
                    )
                )

                if state.delay_seconds > 0:
                    time.sleep(state.delay_seconds)

                if state.redirect_location is not None:
                    self.send_response(302)
                    self.send_header("Location", state.redirect_location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                ping_path = f"{state.base_path}/ping"
                push_path = f"{state.base_path}/push"

                request_path = urllib.parse.unquote(self.path)
                if method == "GET" and request_path == ping_path:
                    status = state.ping_status
                    body = (
                        state.ping_body
                        if state.ping_body is not None
                        else json.dumps(
                            {"code": 200, "message": "pong", "timestamp": 1700000000}
                        ).encode("utf-8")
                    )
                elif method == "POST" and request_path == push_path:
                    status = state.push_status
                    body = (
                        state.push_body
                        if state.push_body is not None
                        else json.dumps(
                            {"code": 200, "message": "success", "timestamp": 1700000001}
                        ).encode("utf-8")
                    )
                else:
                    status = 404
                    body = json.dumps(
                        {"code": 404, "message": "not found", "timestamp": 1700000002}
                    ).encode("utf-8")

                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._handle("GET")

            def do_POST(self) -> None:
                self._handle("POST")

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}{self.state.base_path}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


@pytest.fixture
def fake_bark() -> Iterator[FakeBarkServer]:
    server = FakeBarkServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def run_cli(tmp_path: Path) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run bark-axi in a clean environment isolated to tmp_path."""

    def _run(
        *args: str,
        env_overrides: dict[str, str] | None = None,
        stdin_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "BARK_AXI_CONFIG": str(tmp_path / "config.json"),
        }
        if env_overrides:
            env.update(env_overrides)
        entry_cmd = "import sys; from bark_axi._entry import main; sys.exit(main())"
        return subprocess.run(
            [sys.executable, "-c", entry_cmd, *args],
            env=env,
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=15,
        )

    return _run


def decode_toon(text: str) -> dict[str, Any]:
    decoded = toon_format.decode(text)
    assert isinstance(decoded, dict), f"Expected TOON mapping, got {type(decoded)}: {decoded!r}"
    return decoded


def _hook_environment(tmp_path: Path) -> tuple[Path, Path, dict[str, str], Path]:
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": os.defpath,
        "BARK_AXI_CONFIG": str(home / "config.json"),
    }
    return project, home, env, Path(sys.executable).with_name("bark-axi")


def _setup(
    executable: Path,
    project: Path,
    env: dict[str, str],
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        [str(executable), "setup", "hooks", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if check:
        assert proc.returncode == 0, proc.stdout
    return proc


def decrypt_ciphertext(ciphertext_b64: str, key: str, iv: str) -> dict[str, Any]:
    raw_ciphertext = base64.b64decode(ciphertext_b64, validate=True)
    cipher = Cipher(algorithms.AES(key.encode("utf-8")), modes.CBC(iv.encode("utf-8")))
    decryptor = cipher.decryptor()
    padded = decryptor.update(raw_ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    plaintext = unpadder.update(padded) + unpadder.finalize()
    parsed = json.loads(plaintext.decode("utf-8"))
    assert isinstance(parsed, dict)
    return parsed
