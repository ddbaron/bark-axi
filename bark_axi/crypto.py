"""End-to-end AES-CBC payload encryption matching Bark's documented scheme.

Bark encrypts the UTF-8 JSON notification body with AES-128/192/256-CBC and
PKCS7 padding, base64-encodes the ciphertext, and sends ``ciphertext`` and the
16-byte UTF-8 ``iv`` string alongside ``device_key`` to ``POST /push``.
"""

from __future__ import annotations

import base64
import json
import secrets
import string
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .contracts import AES_IV_SIZE, AES_KEY_SIZES, CliError, failure

_IV_ALPHABET = string.ascii_letters + string.digits


@dataclass(frozen=True)
class EncryptedEnvelope:
    """Encrypted Bark payload ready for JSON transmission."""

    ciphertext: str
    iv: str
    algorithm: str


def validate_encryption_key(key: str, source_label: str) -> str:
    """Validate key UTF-8 byte length and return the corresponding AES algorithm name."""
    raw = key.encode("utf-8")
    algorithm = AES_KEY_SIZES.get(len(raw))
    if algorithm is None:
        raise failure(
            f"Encryption key from {source_label} has invalid length ({len(raw)} bytes).",
            "Use an AES key of exactly 16 bytes (AES-128), 24 bytes (AES-192), "
            "or 32 bytes (AES-256) in UTF-8.",
        )
    return algorithm


def validate_encryption_iv(iv: str, source_label: str) -> None:
    """Validate IV UTF-8 byte length (must be exactly 16 bytes for AES-CBC)."""
    raw = iv.encode("utf-8")
    if len(raw) != AES_IV_SIZE:
        raise failure(
            f"Encryption IV from {source_label} has invalid length ({len(raw)} bytes).",
            "Use an IV of exactly 16 UTF-8 bytes, or clear the static IV to generate "
            "a random 16-character IV per push.",
        )


def generate_iv() -> str:
    """Generate a cryptographically random 16-character ASCII IV (16 UTF-8 bytes)."""
    return "".join(secrets.choice(_IV_ALPHABET) for _ in range(AES_IV_SIZE))


def encrypt_payload(
    payload: Mapping[str, object],
    key: str,
    iv: str | None = None,
) -> EncryptedEnvelope:
    """Encrypt a Bark notification payload dict using AES-CBC with PKCS7 padding."""
    algorithm = validate_encryption_key(key, "configuration")
    effective_iv = generate_iv() if iv is None else iv
    validate_encryption_iv(effective_iv, "configuration")

    key_bytes = key.encode("utf-8")
    iv_bytes = effective_iv.encode("utf-8")
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    padded = padder.update(plaintext) + padder.finalize()

    cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv_bytes))
    encryptor = cipher.encryptor()
    raw_ciphertext = encryptor.update(padded) + encryptor.finalize()

    encoded = base64.b64encode(raw_ciphertext).decode("ascii")
    return EncryptedEnvelope(ciphertext=encoded, iv=effective_iv, algorithm=algorithm)


def decrypt_payload(ciphertext_b64: str, key: str, iv: str) -> dict[str, object]:
    """Decrypt a Bark AES-CBC ciphertext back into its JSON dict (used for verification)."""
    validate_encryption_key(key, "configuration")
    validate_encryption_iv(iv, "configuration")

    try:
        raw_ciphertext = base64.b64decode(ciphertext_b64, validate=True)
    except ValueError:
        raise CliError(
            failure(
                "Invalid base64 ciphertext.",
                "Ensure ciphertext is valid base64.",
            ).exit_code,
            "Invalid base64 ciphertext.",
            "Ensure ciphertext is valid base64.",
        ) from None

    cipher = Cipher(algorithms.AES(key.encode("utf-8")), modes.CBC(iv.encode("utf-8")))
    decryptor = cipher.decryptor()
    padded = decryptor.update(raw_ciphertext) + decryptor.finalize()

    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    plaintext = unpadder.update(padded) + unpadder.finalize()
    result = json.loads(plaintext.decode("utf-8"))
    if not isinstance(result, dict):
        raise failure("Decrypted payload is not a JSON object.", "Verify key and IV match.")
    return result
