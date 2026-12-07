"""Tests for Bark AES-128/192/256-CBC payload encryption, including OpenSSL verification."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from bark_axi import crypto
from bark_axi.contracts import CliError

from .conftest import decrypt_ciphertext


@pytest.mark.parametrize(
    ("key", "expected_alg"),
    [
        ("1234567890123456", "aes-128-cbc"),
        ("123456789012345678901234", "aes-192-cbc"),
        ("12345678901234567890123456789012", "aes-256-cbc"),
    ],
)
def test_encrypt_decrypt_roundtrip(key: str, expected_alg: str) -> None:
    payload = {
        "title": "PR Ready",
        "body": "All checks passed for bark-axi",
        "group": "ci",
        "level": "timeSensitive",
        "sound": "birdsong",
    }
    envelope = crypto.encrypt_payload(payload, key)
    assert envelope.algorithm == expected_alg
    assert len(envelope.iv.encode("utf-8")) == 16
    assert "\n" not in envelope.ciphertext

    recovered = decrypt_ciphertext(envelope.ciphertext, key, envelope.iv)
    assert recovered == payload


def test_dynamic_iv_changes_across_calls() -> None:
    key = "1234567890123456"
    payload = {"body": "same message"}
    e1 = crypto.encrypt_payload(payload, key)
    e2 = crypto.encrypt_payload(payload, key)
    assert e1.iv != e2.iv
    assert e1.ciphertext != e2.ciphertext


def test_invalid_key_length_raises() -> None:
    with pytest.raises(CliError):
        crypto.encrypt_payload({"body": "x"}, "short")


@pytest.mark.parametrize("key", ["é" * 8, "é" * 16])
def test_non_ascii_key_is_rejected(key: str) -> None:
    """The Bark app counts characters, so a multi-byte key is not usable."""
    assert len(key) != len(key.encode("utf-8"))
    with pytest.raises(CliError):
        crypto.encrypt_payload({"body": "x"}, key)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI not installed")
@pytest.mark.parametrize(
    ("key", "openssl_cipher"),
    [
        ("1234567890123456", "-aes-128-cbc"),
        ("123456789012345678901234", "-aes-192-cbc"),
        ("12345678901234567890123456789012", "-aes-256-cbc"),
    ],
)
def test_matches_bark_documented_openssl_example(key: str, openssl_cipher: str) -> None:
    """Verify byte-for-byte compatibility with Bark's documented OpenSSL AES-CBC command."""
    payload = {"body": "test", "sound": "birdsong"}
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    envelope = crypto.encrypt_payload(payload, key)

    proc = subprocess.run(
        [
            "openssl",
            "enc",
            openssl_cipher,
            "-K",
            key.encode("ascii").hex(),
            "-iv",
            envelope.iv.encode("ascii").hex(),
            "-base64",
            "-A",
        ],
        input=plaintext,
        capture_output=True,
        check=True,
        timeout=10,
    )
    expected_b64 = proc.stdout.decode("ascii").strip()
    assert envelope.ciphertext == expected_b64
