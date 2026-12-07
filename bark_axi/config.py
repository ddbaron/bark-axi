"""Configuration file (0600) and environment variable resolution for bark-axi.

Precedence per field: process environment variable > user config file > default.
Secrets are never returned in error messages or logs; ``collect_secrets`` exposes
all raw secret values solely to the output redaction boundary.
"""

from __future__ import annotations

import ipaddress
import json
import os
import stat
import tempfile
import unicodedata
import urllib.parse
from collections.abc import Mapping
from pathlib import Path

from .contracts import (
    CONFIG_PATH_ENV,
    DEFAULT_SERVER_URL,
    DEVICE_KEY_ENV,
    ENCRYPTION_IV_ENV,
    ENCRYPTION_KEY_ENV,
    MAX_CONFIG_BYTES,
    PROG,
    SERVER_ENV,
    ResolvedConfig,
    SecretValue,
    ServerEndpoint,
    failure,
)
from .crypto import validate_encryption_iv, validate_encryption_key

_ALLOWED_CONFIG_KEYS = frozenset({"server", "device_key", "encryption_key", "encryption_iv"})


def _has_whitespace_or_controls(value: str) -> bool:
    return any(ch.isspace() or unicodedata.category(ch).startswith("C") for ch in value)


def _has_controls(value: str) -> bool:
    return any(unicodedata.category(ch).startswith("C") for ch in value)


def resolve_config_path(environ: Mapping[str, str], home: Path | None = None) -> Path:
    """Resolve the user config file path."""
    explicit = environ.get(CONFIG_PATH_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    xdg = environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "bark-axi" / "config.json"
    base_home = Path.home() if home is None else Path(home)
    return base_home / ".config" / "bark-axi" / "config.json"


def display_path(path: Path, home: Path | None = None) -> str:
    """Format a path with the home directory collapsed to ~."""
    resolved = str(path)
    home_str = str(Path.home() if home is None else Path(home)).rstrip(os.sep)
    if home_str:
        if resolved == home_str:
            return "~"
        if resolved.startswith(home_str + os.sep):
            return "~" + resolved[len(home_str) :]
    return resolved


def validate_server_url(raw: str, source: str) -> ServerEndpoint:
    """Validate and normalize a Bark server URL."""
    url = raw.strip()
    if not url or _has_whitespace_or_controls(url) or "?" in url or "#" in url:
        raise failure(
            f"Server URL from {source} is invalid.",
            f"Use an https:// or http:// Bark server URL without query or fragment, "
            f"for example {DEFAULT_SERVER_URL}.",
        )
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise failure(
            f"Server URL from {source} is invalid.",
            f"Use a valid URL such as {DEFAULT_SERVER_URL} or http://127.0.0.1:8080.",
        ) from None

    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise failure(
            f"Server URL from {source} must use https:// or http://.",
            f"Set a valid Bark server URL, for example {DEFAULT_SERVER_URL}.",
        )
    if not parts.netloc or "@" in parts.netloc or not parts.hostname:
        raise failure(
            f"Server URL from {source} must include a host and no username or password.",
            f"Use a clean server URL such as {DEFAULT_SERVER_URL}.",
        )

    base_path = parts.path.rstrip("/")
    hostname = parts.hostname
    is_loopback = _is_loopback_host(hostname)
    normalized = f"{scheme}://{parts.netloc}{base_path}"
    return ServerEndpoint(
        url=normalized,
        scheme=scheme,
        host=hostname,
        port=port,
        base_path=base_path,
        is_loopback=is_loopback,
        source=source,
    )


def _is_loopback_host(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def validate_device_key(raw: str, source_label: str) -> str:
    """Validate a Bark device key without echoing it in errors."""
    key = raw.strip()
    if not key:
        raise failure(
            f"Device key from {source_label} is empty.",
            f"Set a non-empty device key with {PROG} config --device-key-stdin "
            f"or export {DEVICE_KEY_ENV}=...",
        )
    if _has_whitespace_or_controls(key) or "/" in key:
        raise failure(
            f"Device key from {source_label} contains invalid characters.",
            "Copy the device key directly from the Bark iOS app (no spaces, slashes, or newlines).",
        )
    return key


def _read_config_file(path: Path) -> tuple[dict[str, str], bool, bool | None]:
    """Read raw string fields from the JSON config file.

    Returns ``(data, exists, mode_ok)``.
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}, False, None
    except OSError:
        raise failure(
            f"Could not inspect config file {display_path(path)}.",
            f"Check file permissions on {display_path(path)} or set {CONFIG_PATH_ENV}.",
        ) from None

    mode_ok: bool | None = None
    if os.name == "posix":
        mode_ok = (stat.S_IMODE(st.st_mode) & 0o077) == 0

    try:
        raw = path.read_bytes()
    except OSError:
        raise failure(
            f"Could not read config file {display_path(path)}.",
            f"Check file permissions on {display_path(path)} or recreate it with {PROG} config.",
        ) from None

    if len(raw) > MAX_CONFIG_BYTES:
        raise failure(
            f"Config file {display_path(path)} is too large.",
            f"Recreate the config file with {PROG} config.",
        )

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise failure(
            f"Config file {display_path(path)} is not valid UTF-8 JSON.",
            f"Fix or remove {display_path(path)} and reconfigure with {PROG} config.",
        ) from None

    if not isinstance(parsed, dict):
        raise failure(
            f"Config file {display_path(path)} must contain a JSON object.",
            f"Fix or remove {display_path(path)} and reconfigure with {PROG} config.",
        )

    result: dict[str, str] = {}
    for key, value in parsed.items():
        if key not in _ALLOWED_CONFIG_KEYS:
            raise failure(
                f"Config file {display_path(path)} contains an unsupported key: {key}.",
                f"Allowed keys: {', '.join(sorted(_ALLOWED_CONFIG_KEYS))}.",
            )
        if value is None:
            continue
        if not isinstance(value, str):
            raise failure(
                f"Config file {display_path(path)} has a non-string value for {key}.",
                f"Update {key} using {PROG} config.",
            )
        result[key] = value
    return result, True, mode_ok


def load_config(environ: Mapping[str, str], home: Path | None = None) -> ResolvedConfig:
    """Resolve effective configuration from env vars and user config file."""
    path = resolve_config_path(environ, home)
    file_data, exists, mode_ok = _read_config_file(path)

    env_server = environ.get(SERVER_ENV)
    if env_server is not None and env_server.strip():
        server = validate_server_url(env_server, "env")
    elif file_data.get("server", "").strip():
        server = validate_server_url(file_data["server"], "config")
    else:
        server = validate_server_url(DEFAULT_SERVER_URL, "default")

    device_key: SecretValue | None = None
    env_device_key = environ.get(DEVICE_KEY_ENV)
    if env_device_key is not None and env_device_key.strip():
        device_key = SecretValue(validate_device_key(env_device_key, DEVICE_KEY_ENV), "env")
    elif file_data.get("device_key", "").strip():
        device_key = SecretValue(
            validate_device_key(file_data["device_key"], "config file"), "config"
        )

    encryption_key: SecretValue | None = None
    encryption_algorithm: str | None = None
    env_enc_key = environ.get(ENCRYPTION_KEY_ENV)
    if env_enc_key is not None and env_enc_key != "":
        if _has_controls(env_enc_key):
            raise failure(
                f"Encryption key from {ENCRYPTION_KEY_ENV} contains control characters.",
                "Remove control characters or newlines from the encryption key.",
            )
        encryption_algorithm = validate_encryption_key(env_enc_key, ENCRYPTION_KEY_ENV)
        encryption_key = SecretValue(env_enc_key, "env")
    elif file_data.get("encryption_key", "") != "":
        raw_enc_key = file_data["encryption_key"]
        if _has_controls(raw_enc_key):
            raise failure(
                "Encryption key from config file contains control characters.",
                f"Reconfigure it with {PROG} config --encryption-key-stdin.",
            )
        encryption_algorithm = validate_encryption_key(raw_enc_key, "config file")
        encryption_key = SecretValue(raw_enc_key, "config")

    encryption_iv: SecretValue | None = None
    env_enc_iv = environ.get(ENCRYPTION_IV_ENV)
    if env_enc_iv is not None and env_enc_iv != "":
        if _has_controls(env_enc_iv):
            raise failure(
                f"Encryption IV from {ENCRYPTION_IV_ENV} contains control characters.",
                "Use a 16-byte printable IV or unset it for a random IV per push.",
            )
        validate_encryption_iv(env_enc_iv, ENCRYPTION_IV_ENV)
        encryption_iv = SecretValue(env_enc_iv, "env")
    elif file_data.get("encryption_iv", "") != "":
        raw_enc_iv = file_data["encryption_iv"]
        if _has_controls(raw_enc_iv):
            raise failure(
                "Encryption IV from config file contains control characters.",
                f"Reconfigure it with {PROG} config --encryption-iv or --clear-iv.",
            )
        validate_encryption_iv(raw_enc_iv, "config file")
        encryption_iv = SecretValue(raw_enc_iv, "config")

    return ResolvedConfig(
        config_path=path,
        config_exists=exists,
        config_mode_ok=mode_ok,
        server=server,
        device_key=device_key,
        encryption_key=encryption_key,
        encryption_iv=encryption_iv,
        encryption_algorithm=encryption_algorithm,
    )


def save_config_updates(
    environ: Mapping[str, str],
    *,
    server: str | None = None,
    device_key: str | None = None,
    encryption_key: str | None = None,
    encryption_iv: str | None = None,
    clear_encryption: bool = False,
    clear_iv: bool = False,
    home: Path | None = None,
) -> ResolvedConfig:
    """Validate and atomically persist config updates with 0600 permissions."""
    path = resolve_config_path(environ, home)
    existing: dict[str, str] = {}
    if path.exists():
        existing, _, _ = _read_config_file(path)

    updated = dict(existing)

    if server is not None:
        validated_server = validate_server_url(server, "--server")
        updated["server"] = validated_server.url
    if device_key is not None:
        updated["device_key"] = validate_device_key(device_key, "--device-key")
    if clear_encryption:
        updated.pop("encryption_key", None)
        updated.pop("encryption_iv", None)
    if encryption_key is not None:
        if _has_controls(encryption_key):
            raise failure(
                "Encryption key contains control characters.",
                "Provide a 16, 24, or 32 byte key without control characters.",
            )
        validate_encryption_key(encryption_key, "--encryption-key")
        updated["encryption_key"] = encryption_key
    if clear_iv:
        updated.pop("encryption_iv", None)
    if encryption_iv is not None:
        if _has_controls(encryption_iv):
            raise failure(
                "Encryption IV contains control characters.",
                "Provide a 16-byte IV without control characters.",
            )
        validate_encryption_iv(encryption_iv, "--encryption-iv")
        updated["encryption_iv"] = encryption_iv

    _write_secure_json(path, updated)
    return load_config(environ, home)


def _write_secure_json(path: Path, data: Mapping[str, str]) -> None:
    """Write JSON atomically with 0700 parent directory and 0600 file permissions."""
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(parent, 0o700)
    except OSError:
        raise failure(
            f"Could not create config directory {display_path(parent)}.",
            f"Check directory permissions or set {CONFIG_PATH_ENV} to a writable path.",
        ) from None

    payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp_path: Path | None = None
    try:
        fd, raw_tmp = tempfile.mkstemp(prefix=".bark-axi-", suffix=".tmp", dir=str(parent))
        tmp_path = Path(raw_tmp)
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_path, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise failure(
            f"Could not write config file {display_path(path)}.",
            f"Check file permissions or set {CONFIG_PATH_ENV} to a writable path.",
        ) from None


def collect_secrets(
    environ: Mapping[str, str],
    extra: tuple[str, ...] = (),
    home: Path | None = None,
) -> tuple[str, ...]:
    """Collect all raw secret values for output redaction, even if invalid."""
    found: list[str] = []
    for env_name in (DEVICE_KEY_ENV, ENCRYPTION_KEY_ENV, ENCRYPTION_IV_ENV):
        val = environ.get(env_name)
        if val and val.strip():
            found.append(val.strip())
            if val != val.strip():
                found.append(val)

    try:
        path = resolve_config_path(environ, home)
        if path.exists():
            raw = path.read_bytes()
            if len(raw) <= MAX_CONFIG_BYTES:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    for key in ("device_key", "encryption_key", "encryption_iv"):
                        val = parsed.get(key)
                        if isinstance(val, str) and val:
                            found.append(val)
    except Exception:
        pass

    for item in extra:
        if item:
            found.append(item)

    # Deduplicate longest-first so longer secrets redact cleanly before shorter substrings.
    unique = sorted(set(found), key=len, reverse=True)
    return tuple(unique)
