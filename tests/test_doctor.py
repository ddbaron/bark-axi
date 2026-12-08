"""Offline tests for doctor diagnostics against a fake Bark HTTP server."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from bark_axi import commands
from bark_axi.contracts import ParsedCommand, ResolvedConfig, SecretValue, ServerEndpoint

from .conftest import FakeBarkServer, decode_toon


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


def test_doctor_redacts_stripped_device_key(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    stripped_key = "padded-secret-key-abcdef"
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"server": fake_bark.url, "device_key": f"  {stripped_key}  "}),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)
    fake_bark.state.ping_body = json.dumps(
        {"code": 200, "message": f"pong {stripped_key}", "timestamp": 1700000030}
    ).encode("utf-8")

    proc = run_cli("doctor", env_overrides={"BARK_AXI_CONFIG": str(cfg_path)})
    assert proc.returncode == 0
    assert stripped_key not in proc.stdout
    doc = decode_toon(proc.stdout)
    assert "[REDACTED]" in str(doc["server_reachability"])


def test_doctor_survives_unpaired_surrogate_in_ping_message(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    fake_bark.state.ping_body = json.dumps(
        {"code": 200, "message": "pong \udcff", "timestamp": 1700000030}
    ).encode("utf-8")

    proc = run_cli(
        "doctor",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": "surrogate-test-key",
        },
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    doc = decode_toon(proc.stdout)
    assert doc["status"] == "ok"
    assert "unreachable" not in str(doc["server_reachability"])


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


def test_doctor_previews_ping_and_full_preserves_redaction(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    from uuid import uuid4

    marker = uuid4().hex
    message = "x" * 490 + marker + "y" * 30
    fake_bark.state.ping_body = json.dumps({"code": 200, "message": message}).encode()
    env = {"BARK_AXI_SERVER": fake_bark.url, "BARK_AXI_DEVICE_KEY": marker}

    preview = run_cli("doctor", env_overrides=env)
    complete = run_cli("doctor", "--full", env_overrides=env)
    assert preview.returncode == complete.returncode == 0
    assert marker[:10] not in preview.stdout
    assert marker not in complete.stdout

    compact_doc = decode_toon(preview.stdout)
    full_doc = decode_toon(complete.stdout)
    assert compact_doc["problem_count"] == full_doc["problem_count"] == 0
    assert compact_doc["ping_message_original_chars"] == 552
    assert compact_doc["server_reachability"] == "reachable (" + "x" * 490 + "[REDACTED]...)"
    assert "bark-axi doctor --full" in str(compact_doc["help"])
    assert "ping_message_original_chars" not in full_doc
    assert (
        full_doc["server_reachability"] == "reachable (" + "x" * 490 + "[REDACTED]" + "y" * 30 + ")"
    )
    assert "doctor --full" not in str(full_doc["help"])


def test_doctor_counts_independent_failures_and_keeps_both_next_steps(
    fake_bark: FakeBarkServer,
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    fake_bark.state.ping_status = 503
    proc = run_cli("doctor", env_overrides={"BARK_AXI_SERVER": fake_bark.url})

    assert proc.returncode == 1
    doc = decode_toon(proc.stdout)
    assert doc["problem_count"] == 2
    assert "HTTP 503" in str(doc["error"])
    assert "No Bark device key" in str(doc["error"])
    assert isinstance(doc["help"], list) and len(doc["help"]) == 2
    assert "--device-key-stdin" in doc["help"][0]
    assert "bark-axi doctor" in doc["help"][1]
