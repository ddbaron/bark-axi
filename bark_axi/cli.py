"""Strict AXI command-line parser, help documents, dispatch, and output boundary."""

from __future__ import annotations

import os
import sys
import warnings
from collections.abc import Sequence

from . import commands, config, hooks, output
from ._version import VERSION
from .contracts import (
    CONFIG_PATH_ENV,
    DEFAULT_SERVER_URL,
    DEVICE_KEY_ENV,
    ENCRYPTION_KEY_ENV,
    PROG,
    SERVER_ENV,
    VALID_LEVELS,
    CliError,
    ExitCode,
    ParsedCommand,
    usage_error,
)

_VERSION_FLAGS = ("--version", "-v", "-V")
_ROOT_FLAGS = ("--help", "--version", "-v", "-V")
_COMMANDS = ("send", "config", "doctor", "test", "setup", "context")

_VALUE_FLAGS: dict[str, tuple[str, ...]] = {
    "send": (
        "--title",
        "--subtitle",
        "--body",
        "--level",
        "--group",
        "--url",
        "--sound",
        "--icon",
        "--badge",
        "--copy",
    ),
    "config": ("--server",),
    "doctor": (),
    "setup": (),
    "context": (),
    "test": ("--level", "--group", "--sound"),
}

_SWITCH_FLAGS: dict[str, frozenset[str]] = {
    "send": frozenset({"--call", "--auto-copy"}),
    "config": frozenset({"--device-key-stdin", "--encryption-key-stdin", "--clear-encryption"}),
    "doctor": frozenset({"--offline", "--full"}),
    "test": frozenset(),
    "setup": frozenset({"--project", "--user", "--dry-run", "--status", "--uninstall"}),
    "context": frozenset(),
}

_MAX_POSITIONALS: dict[str, int] = {
    "send": 1,
    "config": 0,
    "doctor": 0,
    "test": 0,
    "setup": 1,
    "context": 0,
}

_USAGE: dict[str, str] = {
    "send": (
        f"{PROG} send [--title TEXT] [--subtitle TEXT] [--level LEVEL] [--group NAME] "
        f"[--url URL] [--sound NAME] [--icon URL] [--badge N] [--call] "
        f"[--copy TEXT] [--auto-copy] [--body TEXT | -- <body text>]"
    ),
    "config": (
        f"{PROG} config [--server URL] [--device-key-stdin] [--encryption-key-stdin] "
        f"[--clear-encryption]"
    ),
    "doctor": f"{PROG} doctor [--offline] [--full]",
    "test": f"{PROG} test [--level LEVEL] [--group NAME] [--sound NAME]",
    "setup": f"{PROG} setup hooks [--project | --user] [--status | --uninstall] [--dry-run]",
    "context": f"{PROG} context",
}

_FLAG_SUMMARY: dict[str, tuple[str, ...]] = {
    "send": (
        "--title",
        "--subtitle",
        "--body",
        "--level",
        "--group",
        "--url",
        "--sound",
        "--icon",
        "--badge",
        "--call",
        "--copy",
        "--auto-copy",
        "--help",
    ),
    "config": (
        "--server",
        "--device-key-stdin",
        "--encryption-key-stdin",
        "--clear-encryption",
        "--help",
    ),
    "doctor": ("--offline", "--full", "--help"),
    "test": ("--level", "--group", "--sound", "--help"),
    "setup": tuple(sorted(_SWITCH_FLAGS["setup"])) + ("--help",),
    "context": ("--help",),
}


def _is_option_token(token: str) -> bool:
    return token.startswith("-") and token != "-"


def _option_name(token: str) -> str:
    return token.split("=", 1)[0]


def _printable(value: str) -> str:
    return value.encode("utf-8", "backslashreplace").decode("utf-8")


def _flag_help(name: str) -> str:
    return f"Valid flags for {name}: {', '.join(_FLAG_SUMMARY[name])}; usage: {_USAGE[name]}"


def _missing_value_error(name: str, flag: str) -> CliError:
    printable = _printable(flag)
    return usage_error(
        f"Flag {printable} for {name} needs a value.",
        f"Write {printable} followed by a value, or {printable}=VALUE if the value "
        f"starts with '-'; {_flag_help(name)}",
    )


def _parse_subcommand(name: str, tokens: Sequence[str]) -> ParsedCommand | None:
    value_flags = _VALUE_FLAGS[name]
    switches = _SWITCH_FLAGS[name]
    max_pos = _MAX_POSITIONALS[name]
    options: dict[str, str] = {}
    seen_switches: set[str] = set()
    positionals: list[str] = []
    errors: list[CliError] = []
    help_requested = False
    delimiter = False
    pending: str | None = None

    for token in tokens:
        if pending is not None:
            if not _is_option_token(token):
                options[pending] = token
                pending = None
                continue
            errors.append(_missing_value_error(name, pending))
            pending = None
        if delimiter:
            if len(positionals) < max_pos:
                positionals.append(token)
            else:
                errors.append(
                    usage_error(
                        f"Unexpected extra argument for {name}.",
                        f"Usage: {_USAGE[name]}",
                    )
                )
            continue
        if token == "--":
            delimiter = True
            continue
        if _is_option_token(token):
            flag = _option_name(token)
            if flag == "--help":
                help_requested = True
                continue
            if flag in value_flags:
                if flag in options:
                    errors.append(
                        usage_error(
                            f"Repeated flag for {name}: {_printable(flag)}",
                            f"Give {_printable(flag)} at most once; {_flag_help(name)}",
                        )
                    )
                elif "=" in token:
                    options[flag] = token.split("=", 1)[1]
                else:
                    pending = flag
                continue
            if flag in switches:
                if "=" in token:
                    errors.append(
                        usage_error(
                            f"Flag {_printable(flag)} for {name} does not take a value.",
                            _flag_help(name),
                        )
                    )
                elif flag in seen_switches:
                    errors.append(
                        usage_error(
                            f"Repeated flag for {name}: {_printable(flag)}",
                            f"Give {_printable(flag)} at most once; {_flag_help(name)}",
                        )
                    )
                else:
                    seen_switches.add(flag)
                continue
            errors.append(
                usage_error(
                    f"Unknown flag for {name}: {_printable(flag)}",
                    _flag_help(name),
                )
            )
            continue
        if len(positionals) < max_pos:
            positionals.append(token)
        else:
            errors.append(
                usage_error(
                    f"Unexpected extra argument for {name}.",
                    f"Usage: {_USAGE[name]}",
                )
            )

    if pending is not None:
        errors.append(_missing_value_error(name, pending))
    if help_requested:
        return None
    if errors:
        raise errors[0]
    return ParsedCommand(
        name=name,
        positionals=tuple(positionals),
        options=dict(options),
        switches=frozenset(seen_switches),
    )


def _root_help_document() -> dict[str, object]:
    return {
        "usage": f"{PROG} <command> [options]",
        "commands": [
            "send -- send a push notification to your iPhone via Bark",
            (
                "config -- view or store Bark server URL, device key, and optional "
                "AES encryption (0600)"
            ),
            "doctor -- check configuration and Bark server reachability without sending a push",
            "test -- send an explicit test notification",
            "setup hooks -- opt in to session-start Bark readiness",
            "context -- check Bark readiness with a short ping",
        ],
        "discovery": [
            f"{PROG} -- show local configuration summary and next steps",
            f"{PROG} --help -- show this help",
            f"{PROG} --version, -v, -V -- print the installed version",
            f"{PROG} <command> --help -- show a command's flags, defaults, and examples",
        ],
        "environment": [
            f"{SERVER_ENV} -- Bark server URL (default: {DEFAULT_SERVER_URL})",
            f"{DEVICE_KEY_ENV} -- Bark device key from the iOS app",
            f"{ENCRYPTION_KEY_ENV} -- optional 16/24/32-character ASCII AES-CBC key",
            (
                f"{CONFIG_PATH_ENV} -- override config file path "
                "(default: ~/.config/bark-axi/config.json)"
            ),
        ],
        "help": [f"Run {PROG} <command> --help for flags, defaults, and examples."],
    }


def _command_help_document(name: str) -> dict[str, object]:
    if name == "send":
        return {
            "command": "send -- send a push notification through Bark",
            "usage": _USAGE["send"],
            "flags": [
                "--title TEXT: notification title",
                "--subtitle TEXT: notification subtitle",
                "--body TEXT: notification body (alternative to positional body)",
                f"--level LEVEL: one of {', '.join(VALID_LEVELS)} (default: Bark server default)",
                "--group NAME: notification group in Notification Center and Bark history",
                "--url URL: URL opened when tapping the notification",
                "--sound NAME: Bark notification sound name (e.g. birdsong, alarm)",
                "--icon URL: http(s) image URL for the notification icon (iOS 15+)",
                "--badge N: non-negative integer app badge count",
                "--call: ring continuously for 30 seconds (default: off)",
                "--copy TEXT: custom text copied when tapping Copy",
                "--auto-copy: automatically copy notification text to clipboard (default: off)",
                "--help: show this help",
            ],
            "examples": [
                f'{PROG} send "Build finished"',
                (
                    f'{PROG} send --title "PR Ready" --level timeSensitive --group ci '
                    '--url https://github.com/org/repo/pull/42 "Checks are green"'
                ),
                (
                    f'{PROG} send --title "Disk Full" --level critical --sound alarm '
                    '--body "Root volume at 98%"'
                ),
            ],
        }
    if name == "config":
        return {
            "command": "config -- view or save Bark configuration (0600 file)",
            "usage": _USAGE["config"],
            "flags": [
                f"--server URL: Bark server URL (default: {DEFAULT_SERVER_URL})",
                "--device-key-stdin: read device key from piped stdin",
                "--encryption-key-stdin: read 16/24/32-character ASCII AES key from piped stdin",
                "--clear-encryption: remove stored encryption key",
                "--help: show this help",
            ],
            "notes": (
                "Secrets are stored in ~/.config/bark-axi/config.json with 0600 permissions "
                "and are never printed in stdout, errors, or doctor output."
            ),
            "examples": [
                f"{PROG} config",
                f'printf "%s" "$KEY" | {PROG} config --device-key-stdin',
                f"{PROG} config --server https://bark.example.com",
                f'printf "%s" "$AES_KEY" | {PROG} config --encryption-key-stdin',
            ],
        }
    if name == "doctor":
        return {
            "command": "doctor -- check local config and Bark server reachability without sending",
            "usage": _USAGE["doctor"],
            "flags": [
                "--offline: only verify local config (default: also run GET /ping)",
                "--full: show the complete ping message (default: preview up to 500 characters)",
                "--help: show this help",
            ],
            "examples": [
                f"{PROG} doctor",
                f"{PROG} doctor --offline",
                f"{PROG} doctor --full",
            ],
        }
    if name in ("setup", "context"):
        return _hook_help_document(name)
    return {
        "command": "test -- send an explicit test push notification",
        "usage": _USAGE["test"],
        "flags": [
            f"--level LEVEL: interruption level ({', '.join(VALID_LEVELS)}; default active)",
            f"--group NAME: notification group (default {PROG})",
            "--sound NAME: optional notification sound name",
            "--help: show this help",
        ],
        "examples": [
            f"{PROG} test",
            f"{PROG} test --level passive --group diagnostics",
        ],
    }


def _hook_help_document(name: str) -> dict[str, object]:
    if name == "context":
        return {
            "command": "context -- show local readiness and a bounded GET /ping result",
            "usage": _USAGE[name],
            "flags": ["--help: show this help"],
            "examples": [f"{PROG} context", f"{PROG} context > bark-readiness.toon"],
        }
    return {
        "command": "setup hooks -- opt in to SessionStart for Claude Code, Codex, and OpenCode",
        "usage": _USAGE[name],
        "flags": [
            "--project: use the current directory (default)",
            "--user: use user-level settings",
            "--status: inspect only",
            "--uninstall: remove the Bark entries",
            "--dry-run: show planned changes without writing",
            "--help: show this help",
        ],
        "examples": [
            f"{PROG} setup hooks",
            f"{PROG} setup hooks --user --status",
            f"{PROG} setup hooks --uninstall --dry-run",
        ],
    }


def _execute(args: Sequence[str], secrets: tuple[str, ...]) -> ExitCode:
    if not args:
        output.write_document(commands.home_document(os.environ), secrets=secrets)
        return ExitCode.OK

    first, rest = args[0], list(args[1:])
    if first in _VERSION_FLAGS:
        if rest:
            raise usage_error(
                f"{first} takes no further arguments.",
                f"Run {PROG} {first} on its own, or run {PROG} --help.",
            )
        sys.stdout.write(VERSION + "\n")
        sys.stdout.flush()
        return ExitCode.OK
    if first == "--help":
        if rest:
            raise usage_error(
                "--help takes no further arguments.",
                f"Run {PROG} --help on its own; each command accepts its own --help.",
            )
        output.write_document(_root_help_document(), secrets=secrets)
        return ExitCode.OK
    if _is_option_token(first):
        raise usage_error(
            f"Unknown flag: {_printable(_option_name(first))}",
            f"Valid flags: {', '.join(_ROOT_FLAGS)}; commands: {', '.join(_COMMANDS)}; "
            f"usage: {PROG} <command> [options]",
        )
    if first not in _COMMANDS:
        raise usage_error(
            f"Unknown command: {_printable(first)}",
            f"Supported commands: {', '.join(_COMMANDS)}. Run {PROG} --help for usage.",
        )

    parsed = _parse_subcommand(first, rest)
    if parsed is None:
        output.write_document(_command_help_document(first), secrets=secrets)
        return ExitCode.OK

    if first == "send":
        doc, code = commands.run_send(parsed, os.environ)
    elif first == "config":
        doc, code = commands.run_config(parsed, os.environ)
    elif first == "doctor":
        doc, code = commands.run_doctor(parsed, os.environ)
    elif first == "test":
        doc, code = commands.run_test(parsed, os.environ)
    elif first == "setup":
        doc, code = hooks.run_setup(parsed, os.environ)
    else:
        output.write_document(hooks.context_document(os.environ), secrets=secrets)
        return ExitCode.OK

    # Re-collect secrets in case `config` just stored a new secret via stdin.
    post_secrets = config.collect_secrets(os.environ)
    all_secrets = tuple(sorted(set(secrets + post_secrets), key=len, reverse=True))
    output.write_document(doc, secrets=all_secrets)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    warnings.simplefilter("ignore")
    args = list(sys.argv[1:] if argv is None else argv)
    secrets = config.collect_secrets(os.environ)
    try:
        return int(_execute(args, secrets))
    except CliError as error:
        output.write_document(output.error_document(error), secrets=secrets)
        return int(error.exit_code)
    except Exception:
        internal = CliError(
            ExitCode.FAILURE,
            "An unexpected internal error occurred.",
            "Rerun the command; report the problem if it persists.",
        )
        output.write_document(output.error_document(internal), secrets=secrets)
        return int(ExitCode.FAILURE)
