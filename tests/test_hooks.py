"""Test opt-in hook files and execute their actual readiness command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from .conftest import FakeBarkServer, decode_toon


def test_setup_hook_lifecycle_and_native_command(
    tmp_path: Path,
    fake_bark: FakeBarkServer,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    executable = Path(sys.executable).with_name("bark-axi")
    env = {
        "HOME": str(home),
        "PATH": os.defpath,
        "BARK_AXI_CONFIG": str(home / "config.json"),
    }

    def setup(*args: str) -> dict:
        proc = subprocess.run(
            [str(executable), "setup", "hooks", *args],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, proc.stdout
        return decode_toon(proc.stdout)

    preview = setup("--dry-run")
    assert preview["would_change"] is True
    assert preview["changed"] is False
    assert list(project.iterdir()) == []
    missing = setup("--status")
    assert missing["claude_code"] == missing["codex"] == "missing"

    claude = project / ".claude" / "settings.json"
    codex = project / ".codex" / "hooks.json"
    unrelated = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup",
                    "hooks": [{"type": "command", "command": "printf unrelated"}],
                }
            ]
        },
        "env": {"TEST_FLAG": "true"},
    }
    claude.parent.mkdir()
    claude.write_text(json.dumps(unrelated), encoding="utf-8")
    assert setup()["changed"] is True
    state = setup("--status")
    assert state["claude_code"] == state["codex"] == "installed"
    assert setup()["changed"] is False

    codex_doc = json.loads(codex.read_text())
    session = codex_doc["hooks"]["SessionStart"]
    command = session[0]["hooks"][0]["command"]
    assert session[0]["matcher"] == "startup|resume"
    marker = uuid4().hex
    hook_env = {**env, "BARK_AXI_DEVICE_KEY": marker, "BARK_AXI_SERVER": fake_bark.url}
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        input='{"hook_event_name":"SessionStart","source":"startup"}',
        cwd=project,
        env=hook_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert marker not in (result.stdout + result.stderr)
    assert decode_toon(result.stdout)["ready"] is True
    assert [(req.method, req.path) for req in fake_bark.state.requests] == [("GET", "/ping")]

    session[0]["hooks"][0]["command"] = "/missing/bark-axi context # bark-axi:session-start"
    codex.write_text(json.dumps(codex_doc), encoding="utf-8")
    assert setup("--status")["codex"] == "stale"
    assert setup()["changed"] is True
    repaired = json.loads(codex.read_text())["hooks"]["SessionStart"]
    assert len(repaired) == 1 and repaired[0]["hooks"][0]["command"] == command

    assert setup("--user")["changed"] is True
    assert (home / ".claude" / "settings.json").is_file()
    assert (home / ".codex" / "hooks.json").is_file()
    assert setup("--uninstall")["changed"] is True
    assert json.loads(claude.read_text()) == unrelated
    assert setup("--uninstall")["changed"] is False
    assert setup("--user", "--status")["codex"] == "installed"


def test_context_missing_config_skips_network(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    fake_bark: FakeBarkServer,
) -> None:
    proc = run_cli("context", env_overrides={"BARK_AXI_SERVER": fake_bark.url})
    assert proc.returncode == 0
    assert decode_toon(proc.stdout) == {
        "tool": "bark-axi",
        "configured": False,
        "ready": False,
        "server": fake_bark.url,
        "reachability": "skipped",
    }
    assert not fake_bark.state.requests


@pytest.mark.parametrize(("delay", "state"), [(0, "unreachable"), (5, "timeout")])
def test_context_returns_readiness_even_when_server_is_unavailable(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    fake_bark: FakeBarkServer,
    delay: float,
    state: str,
) -> None:
    fake_bark.state.ping_status = 503
    fake_bark.state.delay_seconds = delay
    started = time.monotonic()
    proc = run_cli(
        "context",
        env_overrides={
            "BARK_AXI_SERVER": fake_bark.url,
            "BARK_AXI_DEVICE_KEY": uuid4().hex,
        },
    )
    assert time.monotonic() - started < 4
    assert proc.returncode == 0 and not proc.stderr
    doc = decode_toon(proc.stdout)
    assert doc["configured"] is True
    assert doc["ready"] is False
    assert doc["reachability"] == state
    assert [(req.method, req.path) for req in fake_bark.state.requests] == [("GET", "/ping")]
