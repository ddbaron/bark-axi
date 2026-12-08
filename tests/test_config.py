"""Tests for bark-axi config persistence, 0600 permissions, env precedence, and redaction."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from bark_axi.contracts import MAX_CONFIG_BYTES

from .conftest import decode_toon


def test_config_stores_0600_and_never_prints_secrets(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "subdir" / "config.json"
    env = {"BARK_AXI_CONFIG": str(cfg_path)}
    secret_device_key = "fake-device-key-987654321"
    secret_aes_key = "0123456789abcdef"

    proc1 = run_cli(
        "config",
        "--server",
        "https://bark.example.com/",
        "--device-key-stdin",
        env_overrides=env,
        stdin_text=secret_device_key + "\n",
    )
    assert proc1.returncode == 0
    assert secret_device_key not in proc1.stdout
    assert secret_device_key not in proc1.stderr
    doc1 = decode_toon(proc1.stdout)
    assert doc1["status"] == "updated"
    assert doc1["server"] == "https://bark.example.com"
    assert doc1["device_key"] == "configured (config)"

    if os.name == "posix":
        file_mode = stat.S_IMODE(cfg_path.stat().st_mode)
        dir_mode = stat.S_IMODE(cfg_path.parent.stat().st_mode)
        assert file_mode == 0o600
        assert dir_mode == 0o700

    proc2 = run_cli(
        "config",
        "--encryption-key-stdin",
        env_overrides=env,
        stdin_text=secret_aes_key,
    )
    assert proc2.returncode == 0
    for secret in (secret_device_key, secret_aes_key):
        assert secret not in proc2.stdout
        assert secret not in proc2.stderr
    doc2 = decode_toon(proc2.stdout)
    assert "aes-128-cbc" in str(doc2["encryption"])
    assert "dynamic (random per push)" in str(doc2["encryption"])

    stored = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert stored["device_key"] == secret_device_key
    assert stored["encryption_key"] == secret_aes_key
    assert "encryption_iv" not in stored

    # Viewing config never prints secrets.
    show = run_cli("config", env_overrides=env)
    assert show.returncode == 0
    for secret in (secret_device_key, secret_aes_key):
        assert secret not in show.stdout


def test_existing_parent_directory_mode_is_preserved(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    if os.name == "posix":
        os.chmod(shared, 0o755)
    cfg_path = shared / "config.json"

    proc = run_cli(
        "config",
        "--server",
        "https://bark.example.com",
        env_overrides={"BARK_AXI_CONFIG": str(cfg_path)},
    )
    assert proc.returncode == 0
    assert cfg_path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(shared.stat().st_mode) == 0o755
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600


def test_env_vars_override_config_file(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "server": "https://config.example.com",
                "device_key": "config-key",
            }
        ),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)

    proc = run_cli(
        "config",
        env_overrides={
            "BARK_AXI_CONFIG": str(cfg_path),
            "BARK_AXI_SERVER": "https://env.example.com/bark/",
            "BARK_AXI_DEVICE_KEY": "env-secret-key",
            "BARK_AXI_ENCRYPTION_KEY": "0123456789abcdef0123456789abcdef",
        },
    )
    assert proc.returncode == 0
    assert "env-secret-key" not in proc.stdout
    assert "0123456789abcdef0123456789abcdef" not in proc.stdout
    doc = decode_toon(proc.stdout)
    assert doc["server"] == "https://env.example.com/bark"
    assert doc["server_source"] == "env"
    assert doc["device_key"] == "configured (env)"
    assert "aes-256-cbc" in str(doc["encryption"])
    assert "dynamic (random per push)" in str(doc["encryption"])


def test_device_key_in_server_url_is_redacted(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    key = "secret-key-in-path-123"
    proc = run_cli(
        "config",
        env_overrides={
            "BARK_AXI_SERVER": f"https://bark.example.com/{key}",
            "BARK_AXI_DEVICE_KEY": key,
        },
    )
    assert proc.returncode == 0
    assert key not in proc.stdout
    assert "[REDACTED]" in str(decode_toon(proc.stdout)["server"])


def test_clear_encryption(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    env = {"BARK_AXI_CONFIG": str(cfg_path)}
    run_cli("config", "--device-key-stdin", env_overrides=env, stdin_text="key-1")
    run_cli(
        "config",
        "--encryption-key-stdin",
        env_overrides=env,
        stdin_text="1234567890123456",
    )

    cleared_enc = run_cli("config", "--clear-encryption", env_overrides=env)
    assert cleared_enc.returncode == 0
    doc_enc = decode_toon(cleared_enc.stdout)
    assert doc_enc["encryption"] == "disabled"


def test_config_validation_and_redaction_on_error(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    bad_key = run_cli("config", "--encryption-key-stdin", stdin_text="too-short")
    assert bad_key.returncode == 2
    assert "too-short" not in bad_key.stdout
    doc = decode_toon(bad_key.stdout)
    assert "invalid length" in str(doc["error"])
    assert "--encryption-key-stdin" in str(doc["error"])

    non_ascii_key = run_cli("config", "--encryption-key-stdin", stdin_text="\u00e9" * 8)
    assert non_ascii_key.returncode == 2
    assert "\u00e9" not in non_ascii_key.stdout
    assert "ASCII" in str(decode_toon(non_ascii_key.stdout)["error"])

    bad_device_key = run_cli("config", "--device-key-stdin", stdin_text="has space")
    assert bad_device_key.returncode == 2
    assert "has space" not in bad_device_key.stdout
    assert "--device-key-stdin" in str(decode_toon(bad_device_key.stdout)["error"])

    bad_server = run_cli("config", "--server", "ftp://example.com")
    assert bad_server.returncode == 2

    env_bad_key = run_cli("config", env_overrides={"BARK_AXI_ENCRYPTION_KEY": "too-short"})
    assert env_bad_key.returncode == 1

    cfg_path = tmp_path / "invalid.json"
    cfg_path.write_text(json.dumps({"server": "ftp://example.com"}), encoding="utf-8")
    os.chmod(cfg_path, 0o600)
    file_bad_server = run_cli("config", env_overrides={"BARK_AXI_CONFIG": str(cfg_path)})
    assert file_bad_server.returncode == 1

    both_stdin = run_cli("config", "--device-key-stdin", "--encryption-key-stdin", stdin_text="abc")
    assert both_stdin.returncode == 2
    assert "abc" not in both_stdin.stdout


def test_invalid_preserved_config_fields_block_update(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    env = {"BARK_AXI_CONFIG": str(cfg_path)}

    cfg_path.write_text(json.dumps({"device_key": "bad key"}), encoding="utf-8")
    os.chmod(cfg_path, 0o600)
    before = cfg_path.read_bytes()
    device_key_update = run_cli("config", "--server", "https://bark.example.com", env_overrides=env)
    assert device_key_update.returncode == 1
    assert cfg_path.read_bytes() == before

    cfg_path.write_text(
        json.dumps({"server": "ftp://example.com", "device_key": "good-key"}),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)
    before = cfg_path.read_bytes()
    server_update = run_cli("config", "--device-key-stdin", env_overrides=env, stdin_text="new-key")
    assert server_update.returncode == 1
    assert cfg_path.read_bytes() == before

    cfg_path.write_text(
        json.dumps(
            {
                "server": "https://bark.example.com",
                "device_key": "good-key",
                "encryption_key": "short",
            }
        ),
        encoding="utf-8",
    )
    os.chmod(cfg_path, 0o600)
    before = cfg_path.read_bytes()
    encryption_key_update = run_cli(
        "config", "--server", "https://bark.example.com", env_overrides=env
    )
    assert encryption_key_update.returncode == 1
    assert cfg_path.read_bytes() == before


def test_oversized_config_update_is_refused_and_preserves_existing(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    env = {"BARK_AXI_CONFIG": str(cfg_path)}
    initial = run_cli("config", "--device-key-stdin", env_overrides=env, stdin_text="original-key")
    assert initial.returncode == 0
    original_bytes = cfg_path.read_bytes()

    oversized_stdin = run_cli(
        "config",
        "--device-key-stdin",
        env_overrides=env,
        stdin_text="k" * (MAX_CONFIG_BYTES + 100),
    )
    assert oversized_stdin.returncode == 2
    assert "too large" in str(decode_toon(oversized_stdin.stdout)["error"]).lower()
    assert cfg_path.read_bytes() == original_bytes

    oversized_server = run_cli(
        "config",
        "--server",
        "https://example.com/" + "a" * (MAX_CONFIG_BYTES + 100),
        env_overrides=env,
    )
    assert oversized_server.returncode == 2
    assert "too large" in str(decode_toon(oversized_server.stdout)["error"]).lower()
    assert cfg_path.read_bytes() == original_bytes

    after = run_cli("config", env_overrides=env)
    assert after.returncode == 0
    assert decode_toon(after.stdout)["device_key"] == "configured (config)"


def test_server_url_port_zero_is_rejected(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    proc = run_cli(
        "config",
        "--server",
        "https://example.com:0",
        env_overrides={"BARK_AXI_CONFIG": str(cfg_path)},
    )
    assert proc.returncode == 2
    assert "port" in str(decode_toon(proc.stdout)["error"]).lower()
    assert not cfg_path.exists()

    env_proc = run_cli(
        "config",
        env_overrides={
            "BARK_AXI_CONFIG": str(cfg_path),
            "BARK_AXI_SERVER": "https://example.com:0",
        },
    )
    assert env_proc.returncode == 1


def test_oversized_config_fails_cleanly_with_recovery_hint(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"
    cfg_path.write_bytes(b"{" + b" " * (MAX_CONFIG_BYTES + 1) + b"}")
    os.chmod(cfg_path, 0o600)
    env = {"BARK_AXI_CONFIG": str(cfg_path)}

    show = run_cli("config", env_overrides=env)
    assert show.returncode == 1
    doc = decode_toon(show.stdout)
    assert "too large" in str(doc["error"])
    assert "Remove" in str(doc["help"])
    assert "config.json" in str(doc["help"])

    update = run_cli("config", "--server", "https://bark.example.com", env_overrides=env)
    assert update.returncode == 1
    update_doc = decode_toon(update.stdout)
    assert "too large" in str(update_doc["error"])
    assert "Remove" in str(update_doc["help"])
