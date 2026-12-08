"""Command implementations for bark-axi: home, send, test, config, and doctor."""

from __future__ import annotations

import os
import re
import shlex
import sys
import unicodedata
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from . import config, crypto, output, transport
from .contracts import (
    DEVICE_KEY_ENV,
    MAX_CONFIG_BYTES,
    PROG,
    VALID_LEVELS,
    CliError,
    ExitCode,
    ParsedCommand,
    PushMessage,
    ResolvedConfig,
    failure,
    usage_error,
)

_LEVEL_HINTS = {
    "time-sensitive": "timeSensitive",
    "timesensitive": "timeSensitive",
    "time_sensitive": "timeSensitive",
    "urgent": "critical",
    "normal": "active",
    "silent": "passive",
}


_PING_PREVIEW_CHARS = 500
_PING_URL = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)


def executable_path() -> str:
    path = os.path.abspath(sys.argv[0])
    return config.display_path(Path(path))


def _has_whitespace_or_controls(value: str) -> bool:
    return any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in value)


def _validate_http_url(parts: urllib.parse.SplitResult, flag_name: str) -> None:
    try:
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise usage_error(
            f"Invalid URL for {flag_name}.",
            f"Pass a URL with a valid host and optional port 1-65535 to {flag_name}.",
        ) from None
    if not hostname or (port is not None and not 1 <= port <= 65535):
        raise usage_error(
            f"Invalid URL for {flag_name}: must include a valid host and port.",
            f"Pass a URL with a host and optional port 1-65535, "
            f"for example https://example.com, to {flag_name}.",
        )


def _validate_url(raw: str, flag_name: str, *, http_only: bool) -> str:
    value = raw.strip()
    if not value or _has_whitespace_or_controls(value):
        raise usage_error(
            f"Invalid URL for {flag_name}.",
            f"Provide a non-empty URL without spaces or control characters for {flag_name}.",
        )
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        raise usage_error(
            f"Invalid URL for {flag_name}.",
            f"Pass a URL with a valid host and optional port 1-65535 to {flag_name}.",
        ) from None
    scheme = parts.scheme.lower()
    if http_only:
        if scheme not in ("https", "http"):
            raise usage_error(
                f"Invalid URL for {flag_name}: must be an http:// or https:// URL.",
                f"Pass an http:// or https:// image URL to {flag_name}.",
            )
        _validate_http_url(parts, flag_name)
    else:
        if not scheme:
            raise usage_error(
                f"Invalid URL for {flag_name}: missing URL scheme.",
                f"Pass a full URL with scheme (e.g. https://... or app://...) to {flag_name}.",
            )
        if scheme in ("https", "http"):
            _validate_http_url(parts, flag_name)
    return value


def _validate_level(raw: str) -> str:
    value = raw.strip()
    if value in VALID_LEVELS:
        return value
    suggestion = _LEVEL_HINTS.get(value.lower())
    if suggestion:
        raise usage_error(
            f"Invalid --level value: {value!r}.",
            f"Use --level {suggestion}. Valid levels: {', '.join(VALID_LEVELS)}.",
        )
    raise usage_error(
        f"Invalid --level value: {value!r}.",
        f"Valid levels for --level: {', '.join(VALID_LEVELS)}.",
    )


def _validate_badge(raw: str) -> int:
    text = raw.strip()
    if text.isdigit():
        try:
            return int(text)
        except ValueError:
            pass
    raise usage_error(
        f"Invalid --badge value: {raw!r}.",
        "Pass a non-negative integer to --badge, e.g. --badge 1.",
    )


def _config_summary(
    cfg: ResolvedConfig,
    *,
    origin_only: bool = False,
) -> dict[str, object]:
    summary: dict[str, object] = {
        "config_path": config.display_path(cfg.config_path),
        "config_exists": cfg.config_exists,
        "server": cfg.server.display_url if origin_only else cfg.server.url,
        "server_source": cfg.server.source,
        "device_key": (
            f"configured ({cfg.device_key.source})" if cfg.device_key is not None else "missing"
        ),
    }
    if cfg.encryption_key is not None:
        summary["encryption"] = (
            f"enabled ({cfg.encryption_algorithm}, {cfg.encryption_key.source}, "
            "iv: dynamic (random per push))"
        )
    else:
        summary["encryption"] = "disabled"
    if cfg.server.scheme == "http" and not cfg.server.is_loopback:
        summary["transport_warning"] = (
            "Plaintext HTTP to a non-loopback host; prefer https:// to protect your device key."
        )
    return summary


def home_document(environ: Mapping[str, str]) -> dict[str, object]:
    """Local orientation view printed when invoked with no arguments."""
    doc: dict[str, object] = {
        "bin": executable_path(),
        "description": "Send iPhone push notifications through Bark.",
    }
    try:
        cfg = config.load_config(environ)
    except CliError as err:
        doc["config"] = {
            "status": "invalid",
            "detail": err.message,
        }
        doc["help"] = [
            err.help_line,
            f"{PROG} doctor --offline -- diagnose local configuration",
            f"{PROG} config --help -- configure server, device key, and optional encryption",
        ]
        return doc

    summary = _config_summary(cfg, origin_only=True)
    del summary["config_path"]
    doc["config"] = summary
    if cfg.device_key is None:
        doc["help"] = [
            f"{PROG} config --device-key-stdin -- save your Bark device key (0600)",
            f"{PROG} doctor -- check configuration and Bark server reachability",
            f"{PROG} send --help -- see notification flags and examples",
        ]
    else:
        doc["help"] = [
            f'{PROG} send --title "<title>" "<message>" -- send a push notification',
            f"{PROG} test -- send an explicit test notification",
            f"{PROG} doctor -- check configuration and Bark server reachability",
            f"{PROG} <command> --help -- flags, defaults, and examples",
        ]
    return doc


def _validate_text_fields(fields: tuple[tuple[str, str | None], ...]) -> None:
    for label, value in fields:
        if value is None:
            continue
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise usage_error(
                f"Invalid text for {label}: it is not valid UTF-8.",
                f"Re-enter {label} with valid UTF-8 text.",
            ) from None


def _build_push_message(parsed: ParsedCommand) -> PushMessage:
    opts = parsed.options
    switches = parsed.switches

    positional_body = parsed.positionals[0] if parsed.positionals else None
    flag_body = opts.get("--body")
    if positional_body is not None and flag_body is not None:
        raise usage_error(
            "Specify the notification body either as a positional argument or with --body, "
            "not both.",
            f'Usage: {PROG} send [--title "<title>"] "<body text>" or --body "<body text>"',
        )

    body = positional_body if positional_body is not None else flag_body
    if body is None or not body.strip():
        raise usage_error(
            "Notification body is required and cannot be empty.",
            f'Usage: {PROG} send [--title "<title>"] "<body text>"',
        )

    title = opts.get("--title")
    subtitle = opts.get("--subtitle")
    level = _validate_level(opts["--level"]) if "--level" in opts else None
    group = opts.get("--group")
    url = _validate_url(opts["--url"], "--url", http_only=False) if "--url" in opts else None
    sound = opts.get("--sound")
    icon = _validate_url(opts["--icon"], "--icon", http_only=True) if "--icon" in opts else None
    badge = _validate_badge(opts["--badge"]) if "--badge" in opts else None
    copy_text = opts.get("--copy")

    _validate_text_fields(
        (
            ("the notification body", body),
            ("--title", title),
            ("--subtitle", subtitle),
            ("--group", group),
            ("--sound", sound),
            ("--copy", copy_text),
        )
    )

    return PushMessage(
        body=body,
        title=title,
        subtitle=subtitle,
        level=level,
        group=group,
        url=url,
        sound=sound,
        icon=icon,
        badge=badge,
        call="--call" in switches,
        copy_text=copy_text,
        auto_copy="--auto-copy" in switches,
    )


def _deliver_message(
    cfg: ResolvedConfig,
    message: PushMessage,
    *,
    status_label: str,
) -> dict[str, object]:
    if cfg.device_key is None:
        raise failure(
            "No Bark device key is configured.",
            f"Run {PROG} config --device-key-stdin (or set {DEVICE_KEY_ENV}) before sending.",
        )

    inner_payload = message.to_bark_payload()
    encrypted = cfg.encryption_key is not None
    if cfg.encryption_key is not None:
        envelope = crypto.encrypt_payload(inner_payload, cfg.encryption_key.value)
        wire_payload: dict[str, object] = {
            "device_key": cfg.device_key.value,
            "ciphertext": envelope.ciphertext,
            "iv": envelope.iv,
        }
        cipher_name: str | None = envelope.algorithm
    else:
        wire_payload = {"device_key": cfg.device_key.value, **inner_payload}
        cipher_name = None

    response = transport.push_notification(cfg.server, wire_payload)

    doc: dict[str, object] = {
        "status": status_label,
        "server": cfg.server.url,
        "encrypted": encrypted,
        "help": [
            f"{PROG} doctor -- check configuration and server reachability",
            f"{PROG} send --help -- see notification options",
        ],
    }
    if cipher_name is not None:
        doc["cipher"] = cipher_name
    if message.level is not None:
        doc["level"] = message.level
    if message.group is not None:
        doc["group"] = message.group
    if response.timestamp is not None:
        doc["timestamp"] = response.timestamp
    return doc


def run_send(
    parsed: ParsedCommand, environ: Mapping[str, str]
) -> tuple[dict[str, object], ExitCode]:
    """Validate flags, load config, and send one push notification."""
    message = _build_push_message(parsed)
    cfg = config.load_config(environ)
    return _deliver_message(cfg, message, status_label="sent"), ExitCode.OK


def run_test(
    parsed: ParsedCommand, environ: Mapping[str, str]
) -> tuple[dict[str, object], ExitCode]:
    """Send an explicit test notification to verify end-to-end delivery."""
    opts = parsed.options
    level = _validate_level(opts["--level"]) if "--level" in opts else "active"
    group = opts.get("--group", PROG)
    sound = opts.get("--sound")
    _validate_text_fields((("--group", group), ("--sound", sound)))
    message = PushMessage(
        title=f"{PROG} test",
        body=f"Test notification from {PROG}.",
        level=level,
        group=group,
        sound=sound,
    )
    cfg = config.load_config(environ)
    return _deliver_message(cfg, message, status_label="test-sent"), ExitCode.OK


def _read_stdin_secret(stream: TextIO, flag_name: str) -> str:
    if stream.isatty():
        raise usage_error(
            f"{flag_name} requires piped stdin and does not prompt interactively.",
            f"Pipe the secret into stdin, e.g. printf '%s' \"$KEY\" | {PROG} config {flag_name}.",
        )
    raw = stream.read(MAX_CONFIG_BYTES + 1).rstrip("\r\n")
    if len(raw) > MAX_CONFIG_BYTES:
        raise usage_error(
            f"Input for {flag_name} is too large.",
            f"Pipe at most {MAX_CONFIG_BYTES} bytes into stdin for {flag_name}.",
        )
    if not raw:
        raise usage_error(
            f"No input received on stdin for {flag_name}.",
            f"Pipe a non-empty value into stdin for {flag_name}.",
        )
    return raw


def run_config(
    parsed: ParsedCommand,
    environ: Mapping[str, str],
    stdin_stream: TextIO | None = None,
) -> tuple[dict[str, object], ExitCode]:
    """Show or update local configuration without ever printing secret values."""
    opts = parsed.options
    switches = parsed.switches
    stream = sys.stdin if stdin_stream is None else stdin_stream

    if "--device-key-stdin" in switches and "--encryption-key-stdin" in switches:
        raise usage_error(
            "Cannot read both --device-key-stdin and --encryption-key-stdin in one command.",
            f"Run {PROG} config --device-key-stdin and {PROG} config --encryption-key-stdin "
            "as separate commands.",
        )
    if "--clear-encryption" in switches and "--encryption-key-stdin" in switches:
        raise usage_error(
            "Cannot combine --clear-encryption with setting an encryption key.",
            "Either set an encryption key or clear it in a separate command.",
        )
    mutating = bool(opts) or bool(switches)
    if not mutating:
        cfg = config.load_config(environ)
        doc = _config_summary(cfg)
        doc["help"] = [
            f"{PROG} config --device-key-stdin -- store device key in 0600 config",
            f"{PROG} config --server <url> -- set Bark server URL",
            f"{PROG} doctor -- verify config and server reachability",
        ]
        return doc, ExitCode.OK

    device_key = (
        _read_stdin_secret(stream, "--device-key-stdin")
        if "--device-key-stdin" in switches
        else None
    )
    encryption_key = (
        _read_stdin_secret(stream, "--encryption-key-stdin")
        if "--encryption-key-stdin" in switches
        else None
    )

    updated = config.save_config_updates(
        environ,
        server=opts.get("--server"),
        device_key=device_key,
        encryption_key=encryption_key,
        clear_encryption="--clear-encryption" in switches,
    )
    doc = {"status": "updated", **_config_summary(updated)}
    doc["help"] = [
        f"{PROG} doctor -- verify configuration and server reachability",
        f"{PROG} test -- send an explicit test notification",
    ]
    return doc, ExitCode.OK


def run_doctor(
    parsed: ParsedCommand,
    environ: Mapping[str, str],
) -> tuple[dict[str, object], ExitCode]:
    """Check local config and Bark server reachability without sending a push."""
    offline = "--offline" in parsed.switches
    cfg = config.load_config(environ)
    doc: dict[str, object] = _config_summary(cfg)

    if cfg.config_exists and cfg.config_mode_ok is False:
        doc["config_permissions"] = "warning (readable by group or others; expected 0600)"
    elif cfg.config_exists and cfg.config_mode_ok is True:
        doc["config_permissions"] = "ok (0600)"
    elif cfg.config_exists:
        doc["config_permissions"] = "not verified on this platform"
    else:
        doc["config_permissions"] = "not created"

    problems: list[str] = []
    help_hints: list[str] = []

    if cfg.device_key is None:
        problems.append("No Bark device key is configured.")
        help_hints.append(f"Run {PROG} config --device-key-stdin or export {DEVICE_KEY_ENV}=<key>.")

    if offline:
        doc["server_reachability"] = "skipped (--offline)"
    else:
        try:
            ping = transport.ping_server(cfg.server)
        except CliError as err:
            doc["server_reachability"] = "unreachable"
            problems.append(err.message)
            help_hints.append(err.help_line)
        else:
            secrets = config.collect_secrets(environ)
            if cfg.server.base_path:
                secrets = (*secrets, cfg.server.base_path)
            # A server message can include a URL with private request data.
            message = _PING_URL.sub("[REDACTED URL]", ping.message)
            preview = output.redact(message, secrets)
            assert isinstance(preview, str)
            if "--full" not in parsed.switches and len(preview) > _PING_PREVIEW_CHARS:
                doc["ping_message_original_chars"] = len(ping.message)
                preview = preview[:_PING_PREVIEW_CHARS] + "..."
                help_hints.append(f"Run {PROG} doctor --full for the complete ping message.")
            doc["server_reachability"] = f"reachable ({preview})"

    doc["problem_count"] = len(problems)
    if problems:
        doc["status"] = "error"
        doc["error"] = " ".join(problems)
        doc["help"] = help_hints
        return doc, ExitCode.FAILURE

    doc["status"] = "ok"
    doc["push_sent"] = False
    if cfg.config_mode_ok is False:
        help_hints.append(
            f"Restrict config permissions with: chmod 600 {shlex.quote(str(cfg.config_path))}"
        )
    if offline:
        help_hints.append(f"Run {PROG} doctor to check server reachability without sending a push.")
    else:
        help_hints.append(f"Run {PROG} test to verify end-to-end delivery to your iPhone.")
    doc["help"] = help_hints
    return doc, ExitCode.OK
