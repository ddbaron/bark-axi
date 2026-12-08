"""Single-request HTTP/HTTPS transport for Bark server endpoints.

Uses stdlib ``http.client`` with explicit deadlines, no redirect following, and
strict error translation so raw server bodies, headers, or credentials never
leak into stdout.
"""

from __future__ import annotations

import http.client
import json
import ssl
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

from .contracts import (
    OPERATION_TIMEOUT_SECONDS,
    PROG,
    CliError,
    ExitCode,
    ServerEndpoint,
    failure,
)

_READ_CHUNK = 65536
_MAX_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class BarkResponse:
    """Parsed JSON response from a Bark server."""

    http_status: int
    code: int
    message: str
    timestamp: int | None


class BarkTimeout(CliError):
    """A transport operation exceeded its deadline."""


def _timeout_error(endpoint: ServerEndpoint, seconds: float) -> BarkTimeout:
    return BarkTimeout(
        ExitCode.FAILURE,
        f"Bark server {endpoint.url} did not respond within {seconds:g} seconds (timeout).",
        f"Check network connectivity and run {PROG} doctor.",
    )


def _connection_error(endpoint: ServerEndpoint) -> CliError:
    return failure(
        f"Could not connect to Bark server {endpoint.url}.",
        f"Check the server URL and network, then run {PROG} doctor.",
    )


def _tls_error(endpoint: ServerEndpoint) -> CliError:
    return failure(
        f"TLS handshake failed when connecting to Bark server {endpoint.url}.",
        "Verify the server's HTTPS certificate and URL, then retry.",
    )


def _unusable_response_error(endpoint: ServerEndpoint) -> CliError:
    return failure(
        f"Bark server {endpoint.url} returned a malformed or unexpected response.",
        f"Verify that {endpoint.url} is a Bark server and run {PROG} doctor.",
    )


def _translate_http_error(
    endpoint: ServerEndpoint,
    status: int,
    bark_message: str | None,
    *,
    request_path: str,
    from_body: bool = False,
) -> CliError:
    label = f"Bark response code {status}" if from_body else f"HTTP {status}"
    if 300 <= status <= 399:
        if from_body:
            return failure(
                f"Bark server {endpoint.url} returned {label}.",
                f"Run {PROG} doctor to verify server health.",
            )
        return failure(
            f"Bark server {endpoint.url} answered with HTTP {status} redirect, "
            f"which {PROG} refuses to follow.",
            f"Configure the final Bark server URL with {PROG} config --server <url>.",
        )

    lower_msg = (bark_message or "").lower()
    if status == 400:
        if "device token" in lower_msg or "key" in lower_msg:
            return failure(
                f"Bark server rejected the device key as unknown or unregistered ({label}).",
                f"Copy the current device key from the Bark iOS app and run "
                f"{PROG} config --device-key-stdin.",
            )
        return failure(
            f"Bark server rejected the push request as invalid ({label}).",
            f"Check your message flags and server configuration, then run {PROG} doctor.",
        )
    if status in (401, 403):
        return failure(
            f"Bark server refused the request ({label}).",
            "Check server access controls or authentication configuration.",
        )
    if status == 404:
        return failure(
            f"Bark endpoint not found on {endpoint.url} for request {request_path} ({label}).",
            f"Verify the server URL with {PROG} config --server <url> and run {PROG} doctor.",
        )
    if status in (408, 504):
        return failure(
            f"Bark server timed out before completing the request ({label}).",
            "Retry the command; if using a self-hosted server, check its logs.",
        )
    if status == 413:
        return failure(
            f"Notification payload was too large for the Bark server ({label}).",
            "Shorten the title, body, or icon/URL fields and retry.",
        )
    if status == 429:
        return failure(
            f"Rate limit reached on the Bark server ({label}).",
            "Wait briefly before sending another notification.",
        )
    if 500 <= status <= 599:
        if "apns" in lower_msg or "baddevicetoken" in lower_msg:
            return failure(
                f"Bark server failed to deliver the push via APNs ({label}).",
                "Verify the device is registered in the Bark app or check self-hosted APNs config.",
            )
        return failure(
            f"Bark server reported a server error ({label}).",
            f"Check server health with {PROG} doctor and retry.",
        )
    return failure(
        f"Unexpected {label} from Bark server {endpoint.url}.",
        f"Run {PROG} doctor to verify server health.",
    )


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("operation budget exhausted")
    return remaining


def _connect(endpoint: ServerEndpoint, deadline: float) -> http.client.HTTPConnection:
    host = endpoint.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    remaining = _remaining(deadline)
    if endpoint.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            host,
            endpoint.port,
            timeout=remaining,
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(host, endpoint.port, timeout=remaining)
    try:
        conn.connect()
    except BaseException:
        conn.close()
        raise
    return conn


def _extend_timeout(conn: http.client.HTTPConnection, deadline: float) -> None:
    remaining = _remaining(deadline)
    conn.timeout = remaining
    sock = conn.sock
    if sock is not None:
        sock.settimeout(remaining)


def _read_body(
    conn: http.client.HTTPConnection,
    response: http.client.HTTPResponse,
    deadline: float,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        _extend_timeout(conn, deadline)
        chunk = response.read(_READ_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_RESPONSE_BYTES:
            raise http.client.HTTPException("response too large")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if response.length:
        raise http.client.IncompleteRead(raw, response.length)
    return raw


def _parse_bark_json(raw: bytes) -> tuple[int | None, str | None, int | None] | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    code = parsed.get("code")
    message = parsed.get("message")
    timestamp = parsed.get("timestamp")
    return (
        code if isinstance(code, int) and not isinstance(code, bool) else None,
        message if isinstance(message, str) else None,
        timestamp if isinstance(timestamp, int) and not isinstance(timestamp, bool) else None,
    )


def _request_json(
    endpoint: ServerEndpoint,
    method: str,
    rel_path: str,
    payload: Mapping[str, object] | None = None,
    timeout_seconds: float = OPERATION_TIMEOUT_SECONDS,
) -> BarkResponse:
    deadline = time.monotonic() + timeout_seconds
    full_path = urllib.parse.quote(f"{endpoint.base_path}{rel_path}", safe="/%")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {
        "Accept": "application/json",
        "Connection": "close",
    }
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"

    conn: http.client.HTTPConnection | None = None
    try:
        conn = _connect(endpoint, deadline)
        _extend_timeout(conn, deadline)
        conn.request(method, full_path, body=body, headers=headers)
        _extend_timeout(conn, deadline)
        response = conn.getresponse()
        status = response.status
        raw = _read_body(conn, response, deadline)
    except CliError:
        raise
    except TimeoutError:
        raise _timeout_error(endpoint, timeout_seconds) from None
    except ssl.SSLError:
        raise _tls_error(endpoint) from None
    except (http.client.RemoteDisconnected, OSError):
        raise _connection_error(endpoint) from None
    except (http.client.HTTPException, UnicodeEncodeError):
        raise _unusable_response_error(endpoint) from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    parsed = _parse_bark_json(raw)
    bark_code = parsed[0] if parsed is not None else None
    bark_message = parsed[1] if parsed is not None else None
    bark_timestamp = parsed[2] if parsed is not None else None

    if status != 200:
        raise _translate_http_error(endpoint, status, bark_message, request_path=full_path)

    if parsed is None or bark_code is None:
        raise _unusable_response_error(endpoint)

    if bark_code != 200:
        raise _translate_http_error(
            endpoint, bark_code, bark_message, request_path=full_path, from_body=True
        )

    return BarkResponse(
        http_status=status,
        code=bark_code,
        message=bark_message or "success",
        timestamp=bark_timestamp,
    )


def ping_server(
    endpoint: ServerEndpoint,
    timeout_seconds: float = OPERATION_TIMEOUT_SECONDS,
) -> BarkResponse:
    """Check Bark server reachability via GET /ping without sending a push."""
    return _request_json(endpoint, "GET", "/ping", payload=None, timeout_seconds=timeout_seconds)


def push_notification(
    endpoint: ServerEndpoint,
    payload: Mapping[str, object],
    timeout_seconds: float = OPERATION_TIMEOUT_SECONDS,
) -> BarkResponse:
    """Send one JSON push payload via POST /push."""
    return _request_json(
        endpoint, "POST", "/push", payload=payload, timeout_seconds=timeout_seconds
    )
