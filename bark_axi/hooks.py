"""Opt-in session-start hooks and a bounded, read-only readiness probe."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from queue import Empty, SimpleQueue

from . import config, transport
from .contracts import PROG, CliError, ExitCode, ParsedCommand, ServerEndpoint, failure, usage_error

_MARKER = "# bark-axi:session-start"
_MATCHER = "startup|resume"
_PING_TIMEOUT = 2.0


def _probe(endpoint: ServerEndpoint, result: SimpleQueue[str]) -> None:
    try:
        transport.ping_server(endpoint, timeout_seconds=_PING_TIMEOUT)
    except transport.BarkTimeout:
        result.put("timeout")
    except (CliError, OSError, ValueError):
        result.put("unreachable")
    else:
        result.put("reachable")


def context_document(environ: Mapping[str, str]) -> dict[str, object]:
    """Check reachability without credentials or a push, even if DNS hangs."""
    doc: dict[str, object] = {
        "tool": PROG,
        "configured": False,
        "ready": False,
        "server": None,
        "reachability": "skipped",
    }
    try:
        cfg = config.load_config(environ)
    except CliError:
        doc["reachability"] = "invalid_config"
        return doc

    doc["server"] = cfg.server.display_url
    doc["configured"] = cfg.device_key is not None
    if cfg.device_key is None:
        return doc

    result: SimpleQueue[str] = SimpleQueue()
    threading.Thread(target=_probe, args=(cfg.server, result), daemon=True).start()
    try:
        doc["reachability"] = result.get(timeout=_PING_TIMEOUT)
    except Empty:
        doc["reachability"] = "timeout"
    doc["ready"] = doc["reachability"] == "reachable"
    return doc


def _hook_command(environ: Mapping[str, str]) -> str:
    executable = Path(sys.argv[0]).absolute()
    candidate = shutil.which(PROG, path=environ.get("PATH", os.defpath))
    command = (
        PROG if candidate and Path(candidate).resolve() == executable.resolve() else str(executable)
    )
    return f"{shlex.quote(command)} context 2>/dev/null || true {_MARKER}"


def _managed(handler: object) -> bool:
    return (
        isinstance(handler, dict)
        and isinstance(handler.get("command"), str)
        and handler["command"].endswith(f" {_MARKER}")
    )


def _read_hooks(path: Path) -> dict:
    if path.is_symlink() or path.parent.is_symlink():
        raise failure(
            f"Hook config path uses a symbolic link: {config.display_path(path)}.",
            f"Use a regular file and directory, then run {PROG} setup hooks again.",
        )
    try:
        if path.exists() and not path.is_file():
            raise ValueError
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(doc, dict):
        raise ValueError
    return doc


def _plan(path: Path, desired: dict, action: str) -> tuple[dict, str, bool]:
    try:
        doc = _read_hooks(path)
        hooks = doc.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError
        session = hooks.get("SessionStart", [])
        if not isinstance(session, list):
            raise ValueError

        others = []
        managed = []
        insert_at = None
        for group in session:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError
            handlers = group["hooks"]
            owned = [handler for handler in handlers if _managed(handler)]
            if not owned:
                others.append(group)
                continue
            if insert_at is None:
                insert_at = len(others)
            managed.append(group)
            remaining = [handler for handler in handlers if not _managed(handler)]
            if remaining:
                others.append({**group, "hooks": remaining})
    except (OSError, UnicodeError, ValueError):
        raise failure(
            f"Cannot read valid hook settings at {config.display_path(path)}.",
            f"Repair the JSON settings and rerun {PROG} setup hooks.",
        ) from None

    state = "missing" if not managed else "installed" if managed == [desired] else "stale"
    if action == "status" or (action == "uninstall" and not managed):
        return doc, state, False

    if action == "install":
        others.insert(len(others) if insert_at is None else insert_at, desired)
    changed = others != session
    if changed:
        if others:
            hooks["SessionStart"] = others
        else:
            hooks.pop("SessionStart", None)
        doc["hooks"] = hooks
    return doc, "installed" if action == "install" else "missing", changed


def _write_hooks(path: Path, doc: dict) -> None:
    temp_path = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".bark-axi-", delete=False
        ) as temp_file:
            temp_path = Path(temp_file.name)
            json.dump(doc, temp_file, indent=2, ensure_ascii=True)
            temp_file.write("\n")
        os.replace(temp_path, path)
    except OSError:
        raise failure(
            f"Could not update hook settings at {config.display_path(path)}.",
            f"Check directory permissions and rerun {PROG} setup hooks.",
        ) from None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def run_setup(
    parsed: ParsedCommand, environ: Mapping[str, str]
) -> tuple[dict[str, object], ExitCode]:
    if parsed.positionals != ("hooks",):
        raise usage_error("Expected setup hooks.", f"Run {PROG} setup hooks --help.")
    switches = parsed.switches
    if {"--user", "--project"} <= switches or {"--status", "--uninstall"} <= switches:
        raise usage_error(
            "Choose one scope and one hook operation.",
            f"Run {PROG} setup hooks with --project or --user, and at most one of "
            "--status and --uninstall.",
        )

    user = "--user" in switches
    scope = "--user" if user else "--project"
    root = Path.home() if user else Path.cwd()
    codex_home = environ.get("CODEX_HOME") if user else None
    codex_dir = Path(codex_home).expanduser() if codex_home else root / ".codex"
    claude_home = environ.get("CLAUDE_CONFIG_DIR") if user else None
    claude_dir = Path(claude_home).expanduser() if claude_home else root / ".claude"
    paths = {
        "claude_code": claude_dir / "settings.json",
        "codex": codex_dir / "hooks.json",
    }
    action = (
        "status"
        if "--status" in switches
        else "uninstall"
        if "--uninstall" in switches
        else "install"
    )
    dry_run = "--dry-run" in switches
    desired = {
        "matcher": _MATCHER,
        "hooks": [{"type": "command", "command": _hook_command(environ), "timeout": 5}],
    }

    plans = {name: _plan(path, desired, action) for name, path in paths.items()}
    would_change = any(changed for _, _, changed in plans.values())
    if not dry_run:
        for name, (doc, _, changed) in plans.items():
            if changed:
                _write_hooks(paths[name], doc)
    result: dict[str, object] = {
        "scope": scope.removeprefix("--"),
        "changed": would_change and not dry_run,
        **{name: state for name, (_, state, _) in plans.items()},
    }
    if dry_run:
        result["would_change"] = would_change
    result["help"] = (
        [
            f"{PROG} setup hooks {scope} --status -- inspect installed hook definitions",
            f"{PROG} context -- check Bark readiness without sending a push",
        ]
        if action == "install"
        else [
            f"{PROG} setup hooks {scope} -- install or repair the session-start hooks",
        ]
    )
    return result, ExitCode.OK
