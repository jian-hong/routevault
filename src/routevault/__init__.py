"""RouteVault: local-first LLM provider router with budgets, failover, and an egress gate."""

from routevault.config import RouteVaultPaths
from routevault.exceptions import (
    BudgetHardStopError,
    ErrorClass,
    GateDeniedError,
    KeyNotFoundError,
    RouteExhaustedError,
    RouteVaultError,
    UpstreamProviderError,
    VaultError,
    VaultUnlockError,
)
from routevault.gate import EgressDecision, EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import (
    AuditRecord,
    BudgetCheckResult,
    BudgetRule,
    BudgetStatus,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderTarget,
    RouteDispatchResult,
)
from routevault.pricing import CostEstimator, ModelRate
from routevault.router import FailoverPolicy, RouteVaultRouter, RoutingTable
from routevault.server import create_app
from routevault.vault import KeyVault, SecretKey
from routevault.version import __version__

__all__ = [
    "AuditRecord",
    "BudgetCheckResult",
    "BudgetHardStopError",
    "BudgetRule",
    "BudgetStatus",
    "ChatCompletionRequest",
    "ChatCompletionResponse",
    "ChatMessage",
    "CostEstimator",
    "EgressDecision",
    "EgressGate",
    "ErrorClass",
    "FailoverPolicy",
    "GateDeniedError",
    "GateMode",
    "KeyNotFoundError",
    "KeyVault",
    "ModelRate",
    "ProviderTarget",
    "RouteDispatchResult",
    "RouteExhaustedError",
    "RouteVaultError",
    "RouteVaultPaths",
    "RouteVaultRouter",
    "RoutingTable",
    "SecretKey",
    "SpendLedger",
    "UpstreamProviderError",
    "VaultError",
    "VaultUnlockError",
    "__version__",
    "create_app",
]
