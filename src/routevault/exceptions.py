"""Domain exceptions for RouteVault."""

from __future__ import annotations

from enum import StrEnum


class ErrorClass(StrEnum):
    """Normalized upstream failure categories used for failover decisions."""

    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    RATE_LIMIT = "rate_limit"
    SERVER_ERROR = "server_error"
    AUTH_ERROR = "auth_error"
    INVALID_REQUEST = "invalid_request"


class RouteVaultError(Exception):
    """Base exception for all RouteVault errors."""


class VaultError(RouteVaultError):
    """Base error for encrypted key vault operations."""


class VaultUnlockError(VaultError):
    """Raised when the vault cannot be decrypted with the provided passphrase."""


class KeyNotFoundError(VaultError):
    """Raised when no encrypted key exists for a requested provider."""


class GateDeniedError(RouteVaultError):
    """Raised when the leave-machine egress gate blocks outbound traffic or key release."""

    def __init__(self, provider: str, host: str, reason: str) -> None:
        self.provider = provider
        self.host = host
        self.reason = reason
        super().__init__(f"Egress gate blocked provider '{provider}' to '{host}': {reason}")


class BudgetHardStopError(RouteVaultError):
    """Raised when a daily or monthly hard budget cap blocks a request."""

    def __init__(
        self,
        provider: str,
        model: str,
        period: str,
        current_spend_usd: float,
        cap_usd: float,
    ) -> None:
        self.provider = provider
        self.model = model
        self.period = period
        self.current_spend_usd = current_spend_usd
        self.cap_usd = cap_usd
        super().__init__(
            f"Hard {period} budget cap reached for {provider}/{model}: "
            f"spent ${current_spend_usd:.6f} of ${cap_usd:.6f} cap"
        )


class UpstreamProviderError(RouteVaultError):
    """Raised when an upstream provider call fails."""

    def __init__(
        self,
        provider: str,
        model: str,
        error_class: ErrorClass,
        message: str,
        status_code: int | None = None,
        left_machine: bool = False,
    ) -> None:
        self.provider = provider
        self.model = model
        self.error_class = error_class
        self.status_code = status_code
        self.left_machine = left_machine
        super().__init__(f"[{provider}/{model}] ({error_class.value}) {message}")


class RouteExhaustedError(RouteVaultError):
    """Raised when every candidate target in a failover chain has failed."""

    def __init__(self, requested_model: str, errors: list[Exception]) -> None:
        self.requested_model = requested_model
        self.errors = errors
        joined = "; ".join(str(err) for err in errors)
        super().__init__(f"All route targets failed for '{requested_model}': {joined}")
