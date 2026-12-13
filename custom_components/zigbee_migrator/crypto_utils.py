"""Cryptographic utilities for encrypted .zbmig migration packages.

Uses AES-256-GCM with PBKDF2-HMAC-SHA256 key derivation via `cryptography`.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .const import ZBMIG_FILE_MAGIC, ZBMIG_KDF_ITERATIONS
from .models import MigrationBundle

_SALT_LEN = 16
_NONCE_LEN = 12


class MigrationCryptoError(Exception):
    """Raised when encryption or decryption of a .zbmig package fails."""


def _derive_key(password: str, salt: bytes) -> bytes:
    """Derive a 256-bit AES key from a user password and random salt."""
    if not password:
        raise MigrationCryptoError("Password must not be empty")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=ZBMIG_KDF_ITERATIONS,
    )
    return kdf.derive(password.encode("utf-8"))


def encrypt_payload(payload: dict[str, Any], password: str) -> bytes:
    """Compress and encrypt a JSON-serializable dict into `.zbmig` binary format."""
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _derive_key(password, salt)

    raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    compressed = zlib.compress(raw_json, level=6)
    aad = ZBMIG_FILE_MAGIC + salt
    ciphertext = AESGCM(key).encrypt(nonce, compressed, aad)
    return ZBMIG_FILE_MAGIC + salt + nonce + ciphertext


def decrypt_payload(blob: bytes, password: str) -> dict[str, Any]:
    """Decrypt and decompress a `.zbmig` binary package."""
    min_len = len(ZBMIG_FILE_MAGIC) + _SALT_LEN + _NONCE_LEN + 16
    if len(blob) < min_len:
        raise MigrationCryptoError("Corrupted or truncated .zbmig file")
    if not blob.startswith(ZBMIG_FILE_MAGIC):
        raise MigrationCryptoError("Invalid .zbmig file header")

    offset = len(ZBMIG_FILE_MAGIC)
    salt = blob[offset : offset + _SALT_LEN]
    offset += _SALT_LEN
    nonce = blob[offset : offset + _NONCE_LEN]
    offset += _NONCE_LEN
    ciphertext = blob[offset:]

    key = _derive_key(password, salt)
    aad = ZBMIG_FILE_MAGIC + salt
    try:
        compressed = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as err:
        raise MigrationCryptoError(
            "Decryption failed: invalid password or tampered archive"
        ) from err

    try:
        raw_json = zlib.decompress(compressed)
        data = json.loads(raw_json.decode("utf-8"))
    except Exception as err:
        raise MigrationCryptoError(f"Failed to decode decrypted payload: {err}") from err

    if not isinstance(data, dict):
        raise MigrationCryptoError("Decrypted payload is not a JSON object")
    return data


def encrypt_bundle_to_file_sync(
    bundle: MigrationBundle, target_path: Path, password: str
) -> Path:
    """Synchronous helper to encrypt and write a MigrationBundle to disk."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    encrypted = encrypt_payload(bundle.to_dict(), password)
    tmp_path = target_path.with_suffix(target_path.suffix + ".tmp")
    tmp_path.write_bytes(encrypted)
    os.replace(tmp_path, target_path)
    return target_path


def decrypt_bundle_from_file_sync(source_path: Path, password: str) -> MigrationBundle:
    """Synchronous helper to read and decrypt a `.zbmig` file."""
    if not source_path.exists():
        raise MigrationCryptoError(f"File not found: {source_path}")
    blob = source_path.read_bytes()
    payload = decrypt_payload(blob, password)
    return MigrationBundle.from_dict(payload)


async def async_encrypt_bundle_to_file(
    hass: Any, bundle: MigrationBundle, target_path: Path, password: str
) -> Path:
    """Encrypt and write a MigrationBundle without blocking the event loop."""
    if hass is not None:
        return await hass.async_add_executor_job(
            encrypt_bundle_to_file_sync, bundle, target_path, password
        )
    return await asyncio.to_thread(
        encrypt_bundle_to_file_sync, bundle, target_path, password
    )


async def async_decrypt_bundle_from_file(
    hass: Any, source_path: Path, password: str
) -> MigrationBundle:
    """Read and decrypt a `.zbmig` file without blocking the event loop."""
    if hass is not None:
        return await hass.async_add_executor_job(
            decrypt_bundle_from_file_sync, source_path, password
        )
    return await asyncio.to_thread(
        decrypt_bundle_from_file_sync, source_path, password
    )
