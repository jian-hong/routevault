"""Unit tests for encrypted KeyVault and leave-machine EgressGate."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from routevault.exceptions import GateDeniedError, KeyNotFoundError, VaultUnlockError
from routevault.gate import EgressGate, GateMode, is_loopback_host
from routevault.vault import KeyVault, SecretKey

FAST_KDF_ITERATIONS = 12_000


def test_vault_encryption_round_trip_and_disk_safety(tmp_path: Path) -> None:
    vault_file = tmp_path / "vault.enc.json"
    vault = KeyVault(vault_file, iterations=FAST_KDF_ITERATIONS)

    raw_openai = "rv-test-openai-secret-value-001"
    raw_anthropic = "rv-test-anthropic-secret-value-002"
    passphrase = "correct-horse-local-passphrase"

    vault.set_key("OpenAI", raw_openai, passphrase)
    vault.set_key("anthropic", raw_anthropic, passphrase)

    disk_text = vault_file.read_text(encoding="utf-8")
    assert raw_openai not in disk_text
    assert raw_anthropic not in disk_text
    assert passphrase not in disk_text

    file_mode = stat.S_IMODE(vault_file.stat().st_mode)
    assert file_mode == 0o600

    assert vault.list_providers(passphrase) == ["anthropic", "openai"]
    openai_secret = vault.get_key("openai", passphrase)
    assert isinstance(openai_secret, SecretKey)
    assert repr(openai_secret) == "SecretKey(provider='openai', value='***')"
    assert str(openai_secret) == "***"
    assert openai_secret.reveal() == raw_openai


def test_vault_wrong_passphrase_and_tamper_detection(tmp_path: Path) -> None:
    vault_file = tmp_path / "vault.enc.json"
    vault = KeyVault(vault_file, iterations=FAST_KDF_ITERATIONS)
    vault.set_key("groq", "rv-test-groq-secret-value", "my-passphrase")

    with pytest.raises(VaultUnlockError):
        vault.get_key("groq", "wrong-passphrase")

    with pytest.raises(KeyNotFoundError):
        vault.get_key("openai", "my-passphrase")

    assert vault.remove_key("groq", "my-passphrase") is True
    assert vault.list_providers("my-passphrase") == []


def test_egress_gate_blocks_unauthorized_hosts_and_modes(tmp_path: Path) -> None:
    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF_ITERATIONS)
    vault.set_key("openai", "rv-test-openai-secret", "local-pass")

    local_gate = EgressGate(mode=GateMode.LOCAL_ONLY)
    loopback_decision = local_gate.authorize("local", "http://127.0.0.1:11434/v1/chat/completions")
    assert loopback_decision.left_machine is False

    with pytest.raises(GateDeniedError, match="local_only"):
        local_gate.authorize_key_release(
            vault,
            "local-pass",
            "openai",
            "https://api.openai.com/v1/chat/completions",
        )

    strict_gate = EgressGate(mode=GateMode.ALLOWLIST, allowed_providers={"openai"})

    with pytest.raises(GateDeniedError, match="canonical host allowlist"):
        strict_gate.authorize_key_release(
            vault,
            "local-pass",
            "openai",
            "https://evil.example.com/v1/chat/completions",
        )

    with pytest.raises(GateDeniedError, match="HTTPS"):
        strict_gate.authorize_key_release(
            vault,
            "local-pass",
            "openai",
            "http://api.openai.com/v1/chat/completions",
        )

    with pytest.raises(GateDeniedError, match="not in the egress allowlist"):
        strict_gate.authorize("groq", "https://api.groq.com/openai/v1/chat/completions")

    secret, decision = strict_gate.authorize_key_release(
        vault,
        "local-pass",
        "openai",
        "https://api.openai.com/v1/chat/completions",
    )
    assert decision.left_machine is True
    assert secret.reveal() == "rv-test-openai-secret"


def test_loopback_detection_and_loopback_key_protection(tmp_path: Path) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("sub.localhost") is True
    assert is_loopback_host("api.openai.com") is False

    vault = KeyVault(tmp_path / "vault.enc.json", iterations=FAST_KDF_ITERATIONS)
    vault.set_key("openai", "rv-test-openai-secret", "local-pass")

    gate = EgressGate(mode=GateMode.ALLOWLIST, allowed_providers={"openai"})
    with pytest.raises(GateDeniedError, match="loopback endpoints"):
        gate.authorize_key_release(
            vault,
            "local-pass",
            "openai",
            "http://127.0.0.1:9999/v1/chat/completions",
        )
