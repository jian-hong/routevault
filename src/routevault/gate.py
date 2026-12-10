"""Leave-machine egress gate controlling outbound network access and API key release."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlparse

from routevault.exceptions import GateDeniedError
from routevault.vault import KeyVault, SecretKey

CANONICAL_PROVIDER_HOSTS: dict[str, frozenset[str]] = {
    "openai": frozenset({"api.openai.com"}),
    "anthropic": frozenset({"api.anthropic.com"}),
    "groq": frozenset({"api.groq.com"}),
}


class GateMode(StrEnum):
    """Outbound egress enforcement mode."""

    ALLOWLIST = "allowlist"
    LOCAL_ONLY = "local_only"
    DENY_ALL = "deny_all"


@dataclass(frozen=True, slots=True)
class EgressDecision:
    """Verified egress decision for a single provider endpoint dispatch."""

    provider: str
    host: str
    scheme: str
    left_machine: bool


def is_loopback_host(host: str) -> bool:
    """Return True if host resolves syntactically to the local loopback interface."""
    normalized = host.strip().lower().strip("[]")
    if not normalized:
        return False
    if normalized == "localhost" or normalized.endswith(".localhost"):
        return True
    try:
        ip_obj = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    return ip_obj.is_loopback


class EgressGate:
    """Enforces whether requests and decrypted API keys are permitted to leave the machine."""

    def __init__(
        self,
        mode: GateMode = GateMode.ALLOWLIST,
        allowed_providers: set[str] | frozenset[str] | None = None,
        custom_provider_hosts: dict[str, set[str]] | None = None,
        allow_loopback_key_release: bool = False,
    ) -> None:
        self.mode = mode
        if allowed_providers is None:
            self.allowed_providers: frozenset[str] = frozenset(CANONICAL_PROVIDER_HOSTS.keys())
        else:
            self.allowed_providers = frozenset(p.strip().lower() for p in allowed_providers if p)

        merged_hosts: dict[str, frozenset[str]] = dict(CANONICAL_PROVIDER_HOSTS)
        if custom_provider_hosts:
            for provider, hosts in custom_provider_hosts.items():
                key = provider.strip().lower()
                cleaned = frozenset(h.strip().lower() for h in hosts if h.strip())
                merged_hosts[key] = merged_hosts.get(key, frozenset()) | cleaned
        self.provider_hosts = merged_hosts
        self.allow_loopback_key_release = allow_loopback_key_release

    def authorize(self, provider: str, endpoint_url: str) -> EgressDecision:
        """Validate outbound destination against gate policy before key decryption."""
        normalized_provider = provider.strip().lower()
        parsed = urlparse(endpoint_url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()

        if scheme not in {"http", "https"} or not host:
            raise GateDeniedError(
                provider=normalized_provider,
                host=host or endpoint_url,
                reason="Invalid or unsupported URL scheme/host",
            )

        if self.mode == GateMode.DENY_ALL:
            raise GateDeniedError(
                provider=normalized_provider,
                host=host,
                reason="Gate mode is deny_all",
            )

        loopback = is_loopback_host(host)
        if loopback:
            return EgressDecision(
                provider=normalized_provider,
                host=host,
                scheme=scheme,
                left_machine=False,
            )

        if self.mode == GateMode.LOCAL_ONLY:
            raise GateDeniedError(
                provider=normalized_provider,
                host=host,
                reason="Gate mode is local_only; non-loopback egress is prohibited",
            )

        if normalized_provider not in self.allowed_providers:
            raise GateDeniedError(
                provider=normalized_provider,
                host=host,
                reason=f"Provider '{normalized_provider}' is not in the egress allowlist",
            )

        if scheme != "https":
            raise GateDeniedError(
                provider=normalized_provider,
                host=host,
                reason="Remote egress requires HTTPS",
            )

        expected_hosts = self.provider_hosts.get(normalized_provider, frozenset())
        if host not in expected_hosts:
            raise GateDeniedError(
                provider=normalized_provider,
                host=host,
                reason=(
                    f"Host '{host}' does not match canonical host allowlist "
                    f"for provider '{normalized_provider}'"
                ),
            )

        return EgressDecision(
            provider=normalized_provider,
            host=host,
            scheme=scheme,
            left_machine=True,
        )

    def authorize_key_release(
        self,
        vault: KeyVault,
        passphrase: str,
        provider: str,
        endpoint_url: str,
    ) -> tuple[SecretKey, EgressDecision]:
        """Authorize outbound destination first, then unlock the provider's API key."""
        decision = self.authorize(provider=provider, endpoint_url=endpoint_url)
        if not decision.left_machine and not self.allow_loopback_key_release:
            raise GateDeniedError(
                provider=decision.provider,
                host=decision.host,
                reason="Vault keys cannot be sent to loopback endpoints unless explicitly enabled",
            )
        secret = vault.get_key(provider=decision.provider, passphrase=passphrase)
        return secret, decision
