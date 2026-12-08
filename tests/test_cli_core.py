"""Tests for bark-axi CLI core: fast --version, home view, help, and grammar."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from bark_axi._version import VERSION

from .conftest import FakeBarkServer, decode_toon


def test_version_flags_print_bare_version(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    for flag in ("--version", "-v", "-V"):
        proc = run_cli(flag)
        assert proc.returncode == 0
        assert proc.stdout == f"{VERSION}\n"
        assert proc.stderr == ""


def test_version_fast_path_skips_heavy_imports() -> None:
    code = (
        "import sys; from bark_axi._entry import main; "
        "rc = main(['--version']); "
        "assert rc == 0; "
        "assert 'toon_format' not in sys.modules; "
        "assert 'cryptography' not in sys.modules; "
        "assert 'bark_axi.cli' not in sys.modules"
    )
    proc = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"{VERSION}\n"


def test_version_latency_relative_to_python_floor(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    # Measure a bare python invocation floor in the same environment.
    t0 = time.monotonic()
    floor_proc = subprocess.run(
        [sys.executable, "-c", "print(1)"], text=True, capture_output=True, timeout=10
    )
    floor_time = max(time.monotonic() - t0, 0.01)
    assert floor_proc.returncode == 0

    t1 = time.monotonic()
    ver_proc = run_cli("--version")
    ver_time = time.monotonic() - t1
    assert ver_proc.returncode == 0
    # Fast path should stay close to the bare Python floor (generous 5x + 150ms margin for CI).
    assert ver_time < floor_time * 5 + 0.15


def test_home_view_unconfigured_exits_zero_without_network(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proc = run_cli()
    assert proc.returncode == 0
    assert proc.stderr == ""
    doc = decode_toon(proc.stdout)
    assert "bin" in doc
    assert "Bark" in str(doc["description"])
    cfg = doc["config"]
    assert isinstance(cfg, dict)
    assert cfg["device_key"] == "missing"
    assert cfg["server"] == "https://api.day.app"
    assert isinstance(doc["help"], list) and len(doc["help"]) >= 2


def test_root_help_and_subcommand_help(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    root = run_cli("--help")
    assert root.returncode == 0
    root_doc = decode_toon(root.stdout)
    assert "usage" in root_doc
    assert isinstance(root_doc["commands"], list)

    for cmd in ("send", "config", "doctor", "test", "setup", "context"):
        proc = run_cli(cmd, "--help")
        assert proc.returncode == 0
        doc = decode_toon(proc.stdout)
        assert "usage" in doc
        assert "examples" in doc


def test_flag_is_not_consumed_as_a_value(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.json"

    help_proc = run_cli("config", "--server", "--help")
    assert help_proc.returncode == 0
    help_doc = decode_toon(help_proc.stdout)
    assert "usage" in help_doc
    assert any("--help" in str(flag) for flag in help_doc["flags"])
    assert not cfg_path.exists()

    missing = run_cli("config", "--server", "--clear-encryption", "--device-key-stdin")
    assert missing.returncode == 2
    assert "needs a value" in str(decode_toon(missing.stdout)["error"])
    assert not cfg_path.exists()


def test_missing_value_hint_suggests_equals_form(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    trailing = run_cli("send", "--title")
    assert trailing.returncode == 2
    assert "--title=VALUE" in str(decode_toon(trailing.stdout)["help"])

    followed = run_cli("send", "--title", "--level", "active", "body")
    assert followed.returncode == 2
    followed_doc = decode_toon(followed.stdout)
    assert "--title" in str(followed_doc["error"])
    assert "--title=VALUE" in str(followed_doc["help"])


def test_unknown_command_and_flags_fail_with_exit_2(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    unknown_cmd = run_cli("bogus")
    assert unknown_cmd.returncode == 2
    doc = decode_toon(unknown_cmd.stdout)
    assert "Unknown command" in str(doc["error"])
    assert "send" in str(doc["help"])

    unknown_root_flag = run_cli("--bogus")
    assert unknown_root_flag.returncode == 2
    doc2 = decode_toon(unknown_root_flag.stdout)
    assert "Unknown flag" in str(doc2["error"])

    unknown_send_flag = run_cli("send", "--bogus", "hello")
    assert unknown_send_flag.returncode == 2
    doc3 = decode_toon(unknown_send_flag.stdout)
    assert "--bogus" in str(doc3["error"])
    assert "--title" in str(doc3["help"])

    missing_val = run_cli("send", "--title")
    assert missing_val.returncode == 2
    doc4 = decode_toon(missing_val.stdout)
    assert "needs a value" in str(doc4["error"])

    repeated = run_cli("send", "--title", "a", "--title", "b", "body")
    assert repeated.returncode == 2
    doc5 = decode_toon(repeated.stdout)
    assert "Repeated flag" in str(doc5["error"])

    switch_val = run_cli("send", "--call=1", "body")
    assert switch_val.returncode == 2
    doc6 = decode_toon(switch_val.stdout)
    assert "does not take a value" in str(doc6["error"])

    removed_iv = run_cli("config", "--encryption-iv", "1234567890123456")
    assert removed_iv.returncode == 2
    assert "Unknown flag" in str(decode_toon(removed_iv.stdout)["error"])

    removed_clear_iv = run_cli("config", "--clear-iv")
    assert removed_clear_iv.returncode == 2
    assert "Unknown flag" in str(decode_toon(removed_clear_iv.stdout)["error"])

    direct_key = run_cli("config", "--device-key", "abc")
    assert direct_key.returncode == 2
    assert "Unknown flag" in str(decode_toon(direct_key.stdout)["error"])

    direct_encryption_key = run_cli("config", "--encryption-key", "1234567890123456")
    assert direct_encryption_key.returncode == 2
    assert "Unknown flag" in str(decode_toon(direct_encryption_key.stdout)["error"])

    extra_version = run_cli("--version", "extra")
    assert extra_version.returncode == 2


def test_home_hides_private_server_route_and_rejects_url_credentials(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    from uuid import uuid4

    marker = uuid4().hex
    home = run_cli(env_overrides={"BARK_AXI_SERVER": f"https://example.test/{marker}"})
    assert home.returncode == 0
    assert marker not in home.stdout + home.stderr
    assert decode_toon(home.stdout)["config"]["server"] == "https://example.test"

    invalid = run_cli("config", "--server", f"https://{marker}@example.test")
    assert invalid.returncode == 2
    assert marker not in invalid.stdout + invalid.stderr
    error = decode_toon(invalid.stdout)
    assert "no username or password" in error["error"]
    assert isinstance(error["help"], list)


def test_reverse_proxy_base_path_typo_is_visible_in_diagnostics(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
) -> None:
    proxied = FakeBarkServer(base_path="/bark")
    try:
        typo = proxied.url.removesuffix("/bark") + "/brk"
        config = decode_toon(run_cli("config", env_overrides={"BARK_AXI_SERVER": typo}).stdout)
        assert config["server"] == typo

        env = {"BARK_AXI_SERVER": typo, "BARK_AXI_DEVICE_KEY": "proxy-key"}
        doctor = run_cli("doctor", env_overrides=env)
        assert doctor.returncode == 1
        doctor_doc = decode_toon(doctor.stdout)
        assert doctor_doc["server"] == typo
        assert typo in str(doctor_doc["error"])
        assert "/brk/ping" in str(doctor_doc["error"])

        send = run_cli("send", "hello", env_overrides=env)
        assert send.returncode == 1
        send_doc = decode_toon(send.stdout)
        assert typo in str(send_doc["error"])
        assert "/brk/push" in str(send_doc["error"])
    finally:
        proxied.close()
