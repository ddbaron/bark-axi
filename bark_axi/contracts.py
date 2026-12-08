"""Cross-module contracts and constants for bark-axi. Standard library only."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path

PROG = "bark-axi"
DIST_NAME = "bark-axi"

DEFAULT_SERVER_URL = "https://api.day.app"

SERVER_ENV = "BARK_AXI_SERVER"
DEVICE_KEY_ENV = "BARK_AXI_DEVICE_KEY"
ENCRYPTION_KEY_ENV = "BARK_AXI_ENCRYPTION_KEY"
CONFIG_PATH_ENV = "BARK_AXI_CONFIG"

VALID_LEVELS = ("active", "timeSensitive", "passive", "critical")
AES_KEY_SIZES = {16: "aes-128-cbc", 24: "aes-192-cbc", 32: "aes-256-cbc"}
AES_IV_SIZE = 16

OPERATION_TIMEOUT_SECONDS = 15.0
MAX_CONFIG_BYTES = 65536


class ExitCode(IntEnum):
    OK = 0
    FAILURE = 1
    USAGE = 2


class CliError(Exception):
    """A translated, user-facing failure. Never carries raw dependency text or secrets."""

    def __init__(self, exit_code: ExitCode, message: str, help_line: str) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.message = message
        self.help_line = help_line


def usage_error(message: str, help_line: str) -> CliError:
    return CliError(ExitCode.USAGE, message, help_line)


def failure(message: str, help_line: str) -> CliError:
    return CliError(ExitCode.FAILURE, message, help_line)


@dataclass(frozen=True)
class ParsedCommand:
    """Grammatically valid subcommand invocation before domain validation."""

    name: str
    positionals: tuple[str, ...]
    options: Mapping[str, str]
    switches: frozenset[str]


@dataclass(frozen=True)
class ServerEndpoint:
    """Validated Bark server endpoint."""

    url: str  # scheme://netloc + optional base_path without trailing slash
    scheme: str  # "https" | "http"
    host: str
    port: int | None
    base_path: str  # "" or "/prefix" (no trailing slash)
    is_loopback: bool
    source: str  # "env" | "config" | "default"

    @property
    def display_url(self) -> str:
        """Display the origin without a potentially private proxy route."""
        return self.url.removesuffix(self.base_path)


@dataclass(frozen=True)
class SecretValue:
    """A resolved secret with its source label; value is excluded from repr()."""

    value: str = field(repr=False)
    source: str  # "env" | "config"


@dataclass(frozen=True)
class ResolvedConfig:
    """Effective configuration resolved from env vars and user config file."""

    config_path: Path
    config_exists: bool
    config_mode_ok: bool | None  # True/False on POSIX when file exists; None otherwise
    server: ServerEndpoint
    device_key: SecretValue | None
    encryption_key: SecretValue | None
    encryption_algorithm: str | None  # "aes-128-cbc" | "aes-192-cbc" | "aes-256-cbc" | None


@dataclass(frozen=True)
class PushMessage:
    """Validated notification payload to send to Bark."""

    body: str
    title: str | None = None
    subtitle: str | None = None
    level: str | None = None
    group: str | None = None
    url: str | None = None
    sound: str | None = None
    icon: str | None = None
    badge: int | None = None
    call: bool = False
    copy_text: str | None = None
    auto_copy: bool = False

    def to_bark_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"body": self.body}
        if self.title is not None:
            payload["title"] = self.title
        if self.subtitle is not None:
            payload["subtitle"] = self.subtitle
        if self.level is not None:
            payload["level"] = self.level
        if self.group is not None:
            payload["group"] = self.group
        if self.url is not None:
            payload["url"] = self.url
        if self.sound is not None:
            payload["sound"] = self.sound
        if self.icon is not None:
            payload["icon"] = self.icon
        if self.badge is not None:
            payload["badge"] = self.badge
        if self.call:
            payload["call"] = "1"
        if self.copy_text is not None:
            payload["copy"] = self.copy_text
        if self.auto_copy:
            payload["autoCopy"] = "1"
        return payload
