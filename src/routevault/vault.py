"""Encrypted local key vault backed by PBKDF2-HMAC-SHA256 and AES-256-GCM."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from routevault.exceptions import KeyNotFoundError, VaultError, VaultUnlockError

DEFAULT_KDF_ITERATIONS = 600_000
SALT_BYTES = 16
NONCE_BYTES = 12
VAULT_VERSION = 1
VAULT_AAD = b"routevault-v1-key-store"


class SecretKey:
    """Wrapper around raw API key text that prevents accidental string/log leakage."""

    __slots__ = ("_value", "provider")

    def __init__(self, provider: str, value: str) -> None:
        if not value:
            raise ValueError("Secret key value must not be empty")
        self.provider = provider
        self._value = value

    def reveal(self) -> str:
        """Return the raw secret string; only call after EgressGate authorization."""
        return self._value

    def __repr__(self) -> str:
        return f"SecretKey(provider={self.provider!r}, value='***')"

    def __str__(self) -> str:
        return "***"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SecretKey):
            return NotImplemented
        return self.provider == other.provider and self._value == other._value


def _derive_aes_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    if not passphrase:
        raise VaultError("Vault passphrase must not be empty")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


class KeyVault:
    """Passphrase-encrypted key store persisted on local disk with 0600 permissions."""

    def __init__(
        self,
        vault_path: Path,
        iterations: int = DEFAULT_KDF_ITERATIONS,
    ) -> None:
        if iterations < 10_000:
            raise ValueError("KDF iterations must be at least 10,000")
        self.vault_path = vault_path
        self.iterations = iterations

    def exists(self) -> bool:
        return self.vault_path.is_file()

    def set_key(self, provider: str, api_key: str, passphrase: str) -> None:
        """Store or update a provider API key inside the encrypted vault."""
        normalized_provider = provider.strip().lower()
        if not normalized_provider:
            raise VaultError("Provider name must not be empty")
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise VaultError("API key must not be empty")

        payload = self._load_plaintext(passphrase) if self.exists() else {"keys": {}}
        now_iso = datetime.now(UTC).isoformat()
        payload["keys"][normalized_provider] = {
            "secret": cleaned_key,
            "updated_at": now_iso,
        }
        self._save_plaintext(payload, passphrase)

    def get_key(self, provider: str, passphrase: str) -> SecretKey:
        """Decrypt and return the wrapped SecretKey for a provider."""
        normalized_provider = provider.strip().lower()
        if not self.exists():
            raise KeyNotFoundError(f"Vault file does not exist at {self.vault_path}")
        payload = self._load_plaintext(passphrase)
        entry = payload.get("keys", {}).get(normalized_provider)
        if not isinstance(entry, dict) or not isinstance(entry.get("secret"), str):
            raise KeyNotFoundError(f"No key stored for provider '{normalized_provider}'")
        return SecretKey(provider=normalized_provider, value=entry["secret"])

    def remove_key(self, provider: str, passphrase: str) -> bool:
        """Remove a provider key from the vault. Returns True if a key was deleted."""
        if not self.exists():
            return False
        normalized_provider = provider.strip().lower()
        payload = self._load_plaintext(passphrase)
        keys_dict = payload.get("keys", {})
        if normalized_provider not in keys_dict:
            return False
        del keys_dict[normalized_provider]
        self._save_plaintext(payload, passphrase)
        return True

    def list_providers(self, passphrase: str) -> list[str]:
        """List stored provider names without returning raw secret values."""
        if not self.exists():
            return []
        payload = self._load_plaintext(passphrase)
        keys_dict = payload.get("keys", {})
        return sorted(str(name) for name in keys_dict)

    def _load_plaintext(self, passphrase: str) -> dict[str, Any]:
        try:
            raw_envelope = json.loads(self.vault_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise VaultError(f"Corrupted or unreadable vault file: {exc}") from exc

        if not isinstance(raw_envelope, dict) or raw_envelope.get("version") != VAULT_VERSION:
            raise VaultError("Unsupported vault format or version")

        try:
            iterations = int(raw_envelope["iterations"])
            salt = base64.b64decode(raw_envelope["salt"])
            nonce = base64.b64decode(raw_envelope["nonce"])
            ciphertext = base64.b64decode(raw_envelope["ciphertext"])
        except (KeyError, ValueError, TypeError) as exc:
            raise VaultError(f"Malformed vault envelope fields: {exc}") from exc

        aes_key = _derive_aes_key(passphrase, salt, iterations)
        aesgcm = AESGCM(aes_key)
        try:
            decrypted_bytes = aesgcm.decrypt(nonce, ciphertext, VAULT_AAD)
        except InvalidTag as exc:
            raise VaultUnlockError("Invalid passphrase or tampered vault ciphertext") from exc

        try:
            parsed = json.loads(decrypted_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultError("Decrypted vault payload is not valid JSON") from exc

        if not isinstance(parsed, dict) or not isinstance(parsed.get("keys"), dict):
            raise VaultError("Decrypted vault payload missing 'keys' map")
        return parsed

    def _save_plaintext(self, payload: dict[str, Any], passphrase: str) -> None:
        parent = self.vault_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(parent, 0o700)

        salt = os.urandom(SALT_BYTES)
        nonce = os.urandom(NONCE_BYTES)
        aes_key = _derive_aes_key(passphrase, salt, self.iterations)
        aesgcm = AESGCM(aes_key)

        plaintext_bytes = json.dumps(payload, sort_keys=True).encode("utf-8")
        ciphertext = aesgcm.encrypt(nonce, plaintext_bytes, VAULT_AAD)

        envelope = {
            "version": VAULT_VERSION,
            "kdf": "pbkdf2-hmac-sha256",
            "cipher": "aes-256-gcm",
            "iterations": self.iterations,
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        serialized = json.dumps(envelope, indent=2) + "\n"

        fd, tmp_name = tempfile.mkstemp(dir=str(parent), prefix=".vault-", suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            os.chmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.vault_path)
            os.chmod(self.vault_path, 0o600)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
