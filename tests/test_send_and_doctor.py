"""Offline end-to-end tests for send, test, and doctor against a fake Bark HTTP server."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from bark_axi import commands
from bark_axi.contracts import ParsedCommand, ResolvedConfig, SecretValue, ServerEndpoint

from .conftest import FakeBarkServer, decode_toon, decrypt_ciphertext


def test_send_plaintext_all_flags(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    secret_key = "fake-key-alpha-123"
    proc = run_cli(
        "send",
        "--title",
        "PR Ready",
        "--subtitle",
        "bark-axi",
        "--level",
        "timeSensitive",
        "--group",
        "ci",
        "--url",
        "https://github.com/ddbaron/bark-axi/pull/1",
        "--sound",
        "birdsong",
        "--icon",
        "https://example.com/icon.png",
        "--badge",
        "3",
        "--call",
        "--copy",
        "pr-1",
        "--auto-copy",
        "All checks passed",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": secret_key,
        },
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    assert secret_key not in proc.stdout
    doc = decode_toon(proc.stdout)
    assert doc["status"] == "sent"
    assert doc["encrypted"] is False
    assert doc["level"] == "timeSensitive"
    assert doc["group"] == "ci"
    assert doc["timestamp"] == 1700000001

    assert len(fake_bark.state.requests) == 1
    req = fake_bark.state.requests[0]
    assert req.method == "POST"
    assert req.path == "/push"
    assert req.body_json == {
        "device_key": secret_key,
        "body": "All checks passed",
        "title": "PR Ready",
        "subtitle": "bark-axi",
        "level": "timeSensitive",
        "group": "ci",
        "url": "https://github.com/ddbaron/bark-axi/pull/1",
        "sound": "birdsong",
        "icon": "https://example.com/icon.png",
        "badge": 3,
        "call": "1",
        "copy": "pr-1",
        "autoCopy": "1",
    }


def test_send_encrypted_hides_plaintext_and_decrypts_cleanly(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    device_key = "fake-device-key-enc"
    aes_key = "12345678901234567890123456789012"
    proc = run_cli(
        "send",
        "--title",
        "Secret Deploy",
        "--group",
        "ops",
        "--body",
        "Production token rotation succeeded",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": device_key,
            "BARK_AXI_ENCRYPTION_KEY": aes_key,
        },
    )
    assert proc.returncode == 0
    assert device_key not in proc.stdout
    assert aes_key not in proc.stdout
    doc = decode_toon(proc.stdout)
    assert doc["status"] == "sent"
    assert doc["encrypted"] is True
    assert doc["cipher"] == "aes-256-cbc"

    assert len(fake_bark.state.requests) == 1
    req = fake_bark.state.requests[0]
    assert req.body_json is not None
    assert set(req.body_json.keys()) == {"device_key", "ciphertext", "iv"}
    assert req.body_json["device_key"] == device_key
    assert b"Secret Deploy" not in req.body_raw
    assert b"Production token rotation" not in req.body_raw

    decrypted = decrypt_ciphertext(
        str(req.body_json["ciphertext"]),
        aes_key,
        str(req.body_json["iv"]),
    )
    assert decrypted == {
        "body": "Production token rotation succeeded",
        "title": "Secret Deploy",
        "group": "ops",
    }


def test_send_validation_errors(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    empty = run_cli("send")
    assert empty.returncode == 2
    assert "required" in str(decode_toon(empty.stdout)["error"])

    both = run_cli("send", "--body", "a", "b")
    assert both.returncode == 2

    bad_level = run_cli("send", "--level", "time-sensitive", "hello")
    assert bad_level.returncode == 2
    assert "timeSensitive" in str(decode_toon(bad_level.stdout)["help"])

    bad_badge = run_cli("send", "--badge=-1", "hello")
    assert bad_badge.returncode == 2

    superscript_badge = run_cli("send", "--badge", "\u00b2", "hello")
    assert superscript_badge.returncode == 2
    assert "--badge" in str(decode_toon(superscript_badge.stdout)["error"])

    huge_badge = run_cli("send", "--badge", "9" * 4301, "hello")
    assert huge_badge.returncode == 2
    assert "--badge" in str(decode_toon(huge_badge.stdout)["error"])

    bad_icon = run_cli("send", "--icon", "file:///etc/passwd", "hello")
    assert bad_icon.returncode == 2

    bad_icon_url = run_cli("send", "--icon", "http://[bad", "hello")
    assert bad_icon_url.returncode == 2
    assert "--icon" in str(decode_toon(bad_icon_url.stdout)["error"])

    bad_tap_url = run_cli("send", "--url", "http://[bad", "hello")
    assert bad_tap_url.returncode == 2
    assert "--url" in str(decode_toon(bad_tap_url.stdout)["error"])

    missing_key = run_cli("send", "hello")
    assert missing_key.returncode == 1
    assert "No Bark device key" in str(decode_toon(missing_key.stdout)["error"])


@pytest.mark.skipif(os.name != "posix", reason="surrogateescape argv is POSIX-specific")
@pytest.mark.parametrize("flag", [None, "--title", "--copy"])
@pytest.mark.parametrize("encrypted", [False, True])
def test_send_rejects_non_utf8_message_text(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    flag: str | None,
    encrypted: bool,
) -> None:
    args = ("send", "\udcff") if flag is None else ("send", flag, "\udcff", "body")
    env = {
        "BARK_AXI_SERVER": fake_bark.url,
        "BARK_AXI_DEVICE_KEY": "utf8-test-key",
    }
    if encrypted:
        env["BARK_AXI_ENCRYPTION_KEY"] = "1234567890123456"

    proc = run_cli(*args, env_overrides=env)
    assert proc.returncode == 2
    assert "UTF-8" in str(decode_toon(proc.stdout)["error"])
    assert fake_bark.state.requests == []


@pytest.mark.skipif(os.name != "posix", reason="surrogateescape argv is POSIX-specific")
@pytest.mark.parametrize("flag", ["--group", "--sound"])
def test_test_command_rejects_non_utf8_text(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    flag: str,
) -> None:
    proc = run_cli(
        "test",
        flag,
        "\udcff",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "utf8-test-key",
        },
    )
    assert proc.returncode == 2
    assert "UTF-8" in str(decode_toon(proc.stdout)["error"])
    assert fake_bark.state.requests == []


def test_send_accepts_valid_utf8_message_text(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    body = "b\u00e4rk \u2713 \u5b8c\u4e86"
    proc = run_cli(
        "send",
        "--title",
        "Gr\u00fc\u00dfe",
        body,
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "utf8-test-key",
        },
    )
    assert proc.returncode == 0
    assert len(fake_bark.state.requests) == 1
    request_body = fake_bark.state.requests[0].body_json
    assert request_body is not None
    assert request_body["body"] == body
    assert request_body["title"] == "Gr\u00fc\u00dfe"


def test_send_rejects_flag_as_missing_value(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proc = run_cli(
        "send",
        "--title",
        "--level",
        "critical",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "parser-test-key",
        },
    )
    assert proc.returncode == 2
    assert "needs a value" in str(decode_toon(proc.stdout)["error"])
    assert "--title" in str(decode_toon(proc.stdout)["error"])
    assert fake_bark.state.requests == []


def test_send_accepts_dash_prefixed_value_after_equals(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proc = run_cli(
        "send",
        "--title=--dash-prefixed",
        "hello",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "equals-test-key",
        },
    )
    assert proc.returncode == 0
    assert len(fake_bark.state.requests) == 1
    body = fake_bark.state.requests[0].body_json
    assert body is not None
    assert body["title"] == "--dash-prefixed"


def test_send_translates_server_errors_and_redacts_echoed_secrets(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    secret_key = "super-secret-device-key-xyz"
    env = {
        "BARK_AXI_SERVER": fake_bark.url,
        "BARK_AXI_DEVICE_KEY": secret_key,
    }

    fake_bark.state.push_status = 400
    fake_bark.state.push_body = json.dumps(
        {
            "code": 400,
            "message": f"failed to get device token for {secret_key}",
            "timestamp": 1700000010,
        }
    ).encode("utf-8")
    proc_400 = run_cli("send", "hello", env_overrides=env)
    assert proc_400.returncode == 1
    assert secret_key not in proc_400.stdout
    doc = decode_toon(proc_400.stdout)
    assert "device key" in str(doc["error"]).lower()
    assert "HTTP 400" in str(doc["error"])

    fake_bark.state.push_status = 200
    fake_bark.state.push_body = None
    fake_bark.state.redirect_location = "https://evil.example.com/push"
    proc_302 = run_cli("send", "hello", env_overrides=env)
    assert proc_302.returncode == 1
    assert "redirect" in str(decode_toon(proc_302.stdout)["error"]).lower()

    fake_bark.state.redirect_location = None
    fake_bark.state.push_status = 500
    fake_bark.state.push_body = json.dumps(
        {"code": 500, "message": "push failed: APNS push failed: BadDeviceToken"}
    ).encode("utf-8")
    proc_500 = run_cli("send", "hello", env_overrides=env)
    assert proc_500.returncode == 1
    assert "APNs" in str(decode_toon(proc_500.stdout)["error"])


@pytest.mark.parametrize("body_code", [400, 302])
def test_send_reports_bark_body_code_not_http_status(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    body_code: int,
) -> None:
    fake_bark.state.push_status = 200
    fake_bark.state.push_body = json.dumps(
        {
            "code": body_code,
            "message": "failed to get device token for bad-key",
            "timestamp": 1700000020,
        }
    ).encode("utf-8")
    proc = run_cli(
        "send",
        "hello",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "bad-key",
        },
    )
    assert proc.returncode == 1
    error = str(decode_toon(proc.stdout)["error"])
    assert f"Bark response code {body_code}" in error
    assert f"HTTP {body_code}" not in error
    assert "redirect" not in error.lower()


def test_doctor_checks_ping_without_sending_push(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    secret_key = "doctor-secret-key"
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"server": fake_bark.url, "device_key": secret_key}),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)

    proc = run_cli("doctor", env_overrides={"BARK_AXI_CONFIG": str(cfg_path)})
    assert proc.returncode == 0
    assert secret_key not in proc.stdout
    doc = decode_toon(proc.stdout)
    assert doc["status"] == "ok"
    assert doc["push_sent"] is False
    assert "reachable" in str(doc["server_reachability"])
    assert len(fake_bark.state.requests) == 1
    assert fake_bark.state.requests[0].method == "GET"
    assert fake_bark.state.requests[0].path == "/ping"


def test_doctor_offline_and_unhealthy_cases(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"server": fake_bark.url, "device_key": "fake-key"}),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o644)

    offline = run_cli("doctor", "--offline", env_overrides={"BARK_AXI_CONFIG": str(cfg_path)})
    assert offline.returncode == 0
    doc = decode_toon(offline.stdout)
    assert doc["server_reachability"] == "skipped (--offline)"
    if os.name == "posix":
        assert "warning" in str(doc["config_permissions"])
    assert len(fake_bark.state.requests) == 0

    # Unreachable server fails doctor with exit 1.
    fake_bark.state.ping_status = 503
    unhealthy = run_cli("doctor", env_overrides={"BARK_AXI_CONFIG": str(cfg_path)})
    assert unhealthy.returncode == 1
    assert decode_toon(unhealthy.stdout)["server_reachability"] == "unreachable"


def test_doctor_reports_permissions_unverified_without_posix_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg = ResolvedConfig(
        config_path=tmp_path / "config.json",
        config_exists=True,
        config_mode_ok=None,
        server=ServerEndpoint(
            url="https://api.day.app",
            scheme="https",
            host="api.day.app",
            port=None,
            base_path="",
            is_loopback=False,
            source="default",
        ),
        device_key=SecretValue("fake-key", "config"),
        encryption_key=None,
        encryption_algorithm=None,
    )
    monkeypatch.setattr(commands.config, "load_config", lambda environ: cfg)
    parsed = ParsedCommand(
        name="doctor", positionals=(), options={}, switches=frozenset({"--offline"})
    )

    doc, code = commands.run_doctor(parsed, {})
    assert code == 0
    assert doc["config_exists"] is True
    assert doc["config_permissions"] == "not verified on this platform"


def test_explicit_test_send(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proc = run_cli(
        "test",
        "--level",
        "passive",
        "--group",
        "diagnostics",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "test-device-key",
        },
    )
    assert proc.returncode == 0
    doc = decode_toon(proc.stdout)
    assert doc["status"] == "test-sent"
    assert doc["level"] == "passive"
    assert doc["group"] == "diagnostics"
    assert len(fake_bark.state.requests) == 1
    req = fake_bark.state.requests[0]
    assert req.path == "/push"
    assert req.body_json is not None
    assert req.body_json["title"] == "bark-axi test"
    assert req.body_json["level"] == "passive"


def test_reverse_proxy_base_path_supported(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proxied = FakeBarkServer(base_path="/bark")
    try:
        proc = run_cli(
            "doctor",
            env_overrides={
                "BARK_AXI_SERVER": proxied.url,
                "BARK_AXI_DEVICE_KEY": "proxy-key",
            },
        )
        assert proc.returncode == 0
        assert len(proxied.state.requests) == 1
        assert proxied.state.requests[0].path == "/bark/ping"
    finally:
        proxied.close()


def test_non_ascii_base_path_is_percent_encoded(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proxied = FakeBarkServer(base_path="/b\u00e4rk")
    try:
        proc = run_cli(
            "doctor",
            env_overrides={
                "BARK_AXI_SERVER": proxied.url,
                "BARK_AXI_DEVICE_KEY": "proxy-key",
            },
        )
        assert proc.returncode == 0
        assert len(proxied.state.requests) == 1
        assert proxied.state.requests[0].path == "/b%C3%A4rk/ping"
    finally:
        proxied.close()
