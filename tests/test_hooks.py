"""Test opt-in hook files and execute their actual readiness commands."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from .conftest import FakeBarkServer, decode_toon

_PLUGIN_RUNNER = """\
import { pathToFileURL } from "node:url"

const plugin = (await import(pathToFileURL(process.env.BARK_AXI_PLUGIN).href)).default
const sessions = JSON.parse(process.env.BARK_AXI_PLUGIN_SESSIONS)
const requests = Number(process.env.BARK_AXI_PLUGIN_REQUESTS)
const runs = []
let contextHook

await plugin.setup({
  location: { directory: process.env.BARK_AXI_PLUGIN_CWD },
  session: {
    hook: async (name, callback) => {
      if (name !== "context") throw new Error(`unexpected hook: ${name}`)
      contextHook = callback
    },
  },
})

for (const sessionID of sessions) {
  for (let index = 0; index < requests; index += 1) {
    const event = { sessionID, system: [] }
    await contextHook(event)
    runs.push(event.system)
  }
}

process.stdout.write(JSON.stringify({ runs }))
"""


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


def _plugin_runs(
    plugin: Path,
    tmp_path: Path,
    env: dict[str, str],
    sessions: list[str],
    session_cwd: Path,
    requests: int = 2,
) -> list[list[dict]]:
    """Run the generated plugin as an ES module against a stub OpenCode V2 context."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to execute the generated OpenCode plugin")
    module = tmp_path / "bark-axi-plugin.mjs"
    module.write_text(plugin.read_text(encoding="utf-8"), encoding="utf-8")
    runner = tmp_path / "opencode-plugin-runner.mjs"
    runner.write_text(_PLUGIN_RUNNER, encoding="utf-8")
    proc = subprocess.run(
        [node, str(runner)],
        env={
            **env,
            "BARK_AXI_PLUGIN": str(module),
            "BARK_AXI_PLUGIN_CWD": str(session_cwd),
            "BARK_AXI_PLUGIN_SESSIONS": json.dumps(sessions),
            "BARK_AXI_PLUGIN_REQUESTS": str(requests),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    runs = json.loads(proc.stdout)["runs"]
    assert isinstance(runs, list)
    return runs


def test_setup_hook_lifecycle_and_native_command(
    tmp_path: Path,
    fake_bark: FakeBarkServer,
) -> None:
    project, home, env, executable = _hook_environment(tmp_path)

    def setup(*args: str) -> dict:
        return decode_toon(_setup(executable, project, env, *args).stdout)

    preview = setup("--dry-run")
    assert preview["would_change"] is True
    assert preview["changed"] is False
    assert preview["claude_code"] == preview["codex"] == preview["opencode"] == "installed"
    assert list(project.iterdir()) == []
    missing = setup("--status")
    assert missing["claude_code"] == missing["codex"] == missing["opencode"] == "missing"

    claude = project / ".claude" / "settings.json"
    codex = project / ".codex" / "hooks.json"
    opencode = project / ".opencode" / "plugins" / "bark-axi.js"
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
    installed = setup()
    assert installed["changed"] is True
    assert installed["claude_code"] == installed["codex"] == installed["opencode"] == "installed"
    state = setup("--status")
    assert state["claude_code"] == state["codex"] == state["opencode"] == "installed"
    unchanged = setup()
    assert unchanged["changed"] is False
    assert unchanged["claude_code"] == unchanged["codex"] == unchanged["opencode"] == "unchanged"
    plugin = opencode.read_text(encoding="utf-8")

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

    opencode.write_text(plugin + "\n// local edit\n", encoding="utf-8")
    assert setup("--status")["opencode"] == "stale"
    assert setup()["changed"] is True
    assert opencode.read_text(encoding="utf-8") == plugin

    assert setup("--user")["changed"] is True
    assert (home / ".claude" / "settings.json").is_file()
    assert (home / ".codex" / "hooks.json").is_file()
    assert (home / ".config" / "opencode" / "plugins" / "bark-axi.js").is_file()
    assert setup("--uninstall")["changed"] is True
    assert json.loads(claude.read_text()) == unrelated
    assert not opencode.exists()
    assert setup("--uninstall")["changed"] is False
    user_state = setup("--user", "--status")
    assert user_state["codex"] == user_state["opencode"] == "installed"


def test_opencode_plugin_injects_compact_readiness(
    tmp_path: Path,
    fake_bark: FakeBarkServer,
) -> None:
    project, _, env, executable = _hook_environment(tmp_path)
    _setup(executable, project, env)
    plugin = project / ".opencode" / "plugins" / "bark-axi.js"
    marker = uuid4().hex
    hook_env = {**env, "BARK_AXI_DEVICE_KEY": marker, "BARK_AXI_SERVER": fake_bark.url}
    expected = decode_toon(
        subprocess.run(
            [str(executable), "context"],
            cwd=project,
            env=hook_env,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    )
    assert expected["ready"] is True
    fake_bark.state.requests.clear()

    runs = _plugin_runs(plugin, tmp_path, hook_env, ["first", "second"], project)

    assert len(runs) == 4
    for system in runs:
        assert len(system) == 1
        assert system[0]["type"] == "text"
        assert decode_toon(system[0]["text"]) == expected
        assert marker not in system[0]["text"]
    assert [(req.method, req.path) for req in fake_bark.state.requests] == [
        ("GET", "/ping"),
        ("GET", "/ping"),
    ]


def test_opencode_plugin_stays_silent_when_the_probe_cannot_run(
    tmp_path: Path,
    fake_bark: FakeBarkServer,
) -> None:
    project, _, env, executable = _hook_environment(tmp_path)
    _setup(executable, project, env)
    plugin = project / ".opencode" / "plugins" / "bark-axi.js"
    hook_env = {**env, "BARK_AXI_DEVICE_KEY": uuid4().hex, "BARK_AXI_SERVER": fake_bark.url}

    runs = _plugin_runs(plugin, tmp_path, hook_env, ["broken"], tmp_path / "missing")

    assert len(runs) == 2
    assert all(system == [] for system in runs)
    assert not fake_bark.state.requests


def test_opencode_setup_leaves_an_unmanaged_plugin_alone(tmp_path: Path) -> None:
    project, _, env, executable = _hook_environment(tmp_path)
    plugin = project / ".opencode" / "plugins" / "bark-axi.js"
    plugin.parent.mkdir(parents=True)
    original = "export default {}\n"
    plugin.write_text(original, encoding="utf-8")

    assert decode_toon(_setup(executable, project, env, "--status").stdout)["opencode"] == (
        "conflict"
    )

    refused = _setup(executable, project, env, check=False)
    assert refused.returncode == 1
    refused_doc = decode_toon(refused.stdout)
    assert refused_doc["opencode"] == "failed"
    assert refused_doc["claude_code"] == refused_doc["codex"] == "installed"
    assert refused_doc["changed"] is True
    assert refused_doc["errors"][0]["target"] == "opencode"
    assert refused_doc["errors"][0]["error"].startswith("Refusing")
    assert plugin.read_text(encoding="utf-8") == original
    assert (project / ".claude" / "settings.json").is_file()
    assert (project / ".codex" / "hooks.json").is_file()

    removed = decode_toon(_setup(executable, project, env, "--uninstall").stdout)
    assert removed["opencode"] == "conflict"
    assert removed["changed"] is True
    assert plugin.read_text(encoding="utf-8") == original


def test_setup_reports_each_target_independently(tmp_path: Path) -> None:
    project, _, env, executable = _hook_environment(tmp_path)
    codex = project / ".codex" / "hooks.json"
    codex.parent.mkdir()
    broken = "{not json"
    codex.write_text(broken, encoding="utf-8")

    preview = _setup(executable, project, env, "--dry-run", check=False)
    assert preview.returncode == 1
    preview_doc = decode_toon(preview.stdout)
    assert preview_doc["claude_code"] == preview_doc["opencode"] == "installed"
    assert preview_doc["codex"] == "failed"
    assert preview_doc["changed"] is False
    assert preview_doc["would_change"] is True

    installed = _setup(executable, project, env, check=False)
    assert installed.returncode == 1
    doc = decode_toon(installed.stdout)
    assert doc["changed"] is True
    assert doc["claude_code"] == doc["opencode"] == "installed"
    assert doc["codex"] == "failed"
    assert doc["errors"][0]["target"] == "codex"
    assert doc["errors"][0]["error"].startswith("Cannot read valid hook settings")
    assert any("Repair the JSON settings" in line for line in doc["help"])
    assert (project / ".claude" / "settings.json").is_file()
    assert (project / ".opencode" / "plugins" / "bark-axi.js").is_file()
    assert codex.read_text(encoding="utf-8") == broken

    inspected = _setup(executable, project, env, "--status", check=False)
    assert inspected.returncode == 1
    status = decode_toon(inspected.stdout)
    assert status["claude_code"] == status["opencode"] == "installed"
    assert status["codex"] == "failed"
    assert status["errors"][0]["target"] == "codex"

    removed = _setup(executable, project, env, "--uninstall", check=False)
    assert removed.returncode == 1
    uninstalled = decode_toon(removed.stdout)
    assert uninstalled["changed"] is True
    assert uninstalled["claude_code"] == uninstalled["opencode"] == "missing"
    assert uninstalled["codex"] == "failed"
    assert json.loads((project / ".claude" / "settings.json").read_text()) == {"hooks": {}}
    assert not (project / ".opencode" / "plugins" / "bark-axi.js").exists()
    assert codex.read_text(encoding="utf-8") == broken


@pytest.mark.skipif(os.name != "posix", reason="symlink behavior is POSIX-specific")
def test_setup_follows_symlinked_user_config(tmp_path: Path) -> None:
    project, home, env, executable = _hook_environment(tmp_path)
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()

    claude_settings = dotfiles / "claude-settings.json"
    claude_settings.write_text("{}", encoding="utf-8")
    (home / ".claude").mkdir()
    (home / ".claude" / "settings.json").symlink_to(claude_settings)
    codex_dir = dotfiles / "codex"
    codex_dir.mkdir()
    (home / ".codex").symlink_to(codex_dir, target_is_directory=True)
    opencode_dir = dotfiles / "opencode"
    opencode_dir.mkdir()
    (home / ".config").mkdir()
    (home / ".config" / "opencode").symlink_to(opencode_dir, target_is_directory=True)

    installed = decode_toon(_setup(executable, project, env, "--user").stdout)
    assert installed["claude_code"] == installed["codex"] == installed["opencode"] == "installed"
    assert (home / ".claude" / "settings.json").is_symlink()
    assert (home / ".codex").is_symlink()
    assert (home / ".config" / "opencode").is_symlink()
    assert json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    assert (codex_dir / "hooks.json").is_file()
    assert (opencode_dir / "plugins" / "bark-axi.js").is_file()

    state = decode_toon(_setup(executable, project, env, "--user", "--status").stdout)
    assert state["claude_code"] == state["codex"] == state["opencode"] == "installed"

    removed = decode_toon(_setup(executable, project, env, "--user", "--uninstall").stdout)
    assert removed["claude_code"] == removed["codex"] == removed["opencode"] == "missing"
    assert (home / ".claude" / "settings.json").is_symlink()
    assert (home / ".codex").is_symlink()
    assert (home / ".config" / "opencode").is_symlink()
    assert not (opencode_dir / "plugins" / "bark-axi.js").exists()


def test_opencode_user_scope_honors_opencode_config_dir(tmp_path: Path) -> None:
    project, home, env, executable = _hook_environment(tmp_path)
    xdg = home / "xdg"
    custom = tmp_path / "custom-opencode"
    xdg_env = {**env, "XDG_CONFIG_HOME": str(xdg)}
    custom_env = {**xdg_env, "OPENCODE_CONFIG_DIR": str(custom)}

    xdg_install = decode_toon(_setup(executable, project, xdg_env, "--user").stdout)
    assert xdg_install["opencode"] == "installed"
    xdg_plugin = xdg / "opencode" / "plugins" / "bark-axi.js"
    assert xdg_plugin.is_file()
    assert not (home / ".config" / "opencode" / "plugins" / "bark-axi.js").exists()

    xdg_status = decode_toon(_setup(executable, project, xdg_env, "--user", "--status").stdout)
    assert xdg_status["opencode"] == "installed"

    custom_install = decode_toon(_setup(executable, project, custom_env, "--user").stdout)
    assert custom_install["opencode"] == "installed"
    custom_plugin = custom / "plugins" / "bark-axi.js"
    assert custom_plugin.is_file()
    assert xdg_plugin.is_file()

    custom_removed = decode_toon(
        _setup(executable, project, custom_env, "--user", "--uninstall").stdout
    )
    assert custom_removed["opencode"] == "missing"
    assert not custom_plugin.exists()
    assert xdg_plugin.is_file()

    xdg_removed = decode_toon(_setup(executable, project, xdg_env, "--user", "--uninstall").stdout)
    assert xdg_removed["opencode"] == "missing"
    assert not xdg_plugin.exists()


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="requires POSIX directory permissions without root",
)
def test_setup_continues_after_a_write_failure(tmp_path: Path) -> None:
    project, _, env, executable = _hook_environment(tmp_path)
    claude_dir = project / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text("{}", encoding="utf-8")
    os.chmod(claude_dir, 0o500)
    try:
        proc = _setup(executable, project, env, check=False)
    finally:
        os.chmod(claude_dir, 0o700)

    assert proc.returncode == 1
    doc = decode_toon(proc.stdout)
    assert doc["changed"] is True
    assert doc["claude_code"] == "failed"
    assert doc["codex"] == doc["opencode"] == "installed"
    assert doc["errors"][0]["target"] == "claude_code"
    assert (project / ".codex" / "hooks.json").is_file()
    assert (project / ".opencode" / "plugins" / "bark-axi.js").is_file()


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
