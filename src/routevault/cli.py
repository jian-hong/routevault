"""Command-line interface for RouteVault (serve, keys, budget, audit)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Sequence

import uvicorn

from routevault.config import RouteVaultPaths
from routevault.exceptions import RouteVaultError
from routevault.gate import EgressGate, GateMode
from routevault.ledger import SpendLedger
from routevault.models import BudgetRule, ChatCompletionRequest, ChatMessage, ProviderTarget
from routevault.router import RouteVaultRouter, RoutingTable
from routevault.server import create_app
from routevault.vault import DEFAULT_KDF_ITERATIONS, KeyVault
from routevault.version import __version__


def _resolve_passphrase(explicit: str | None, prompt_text: str = "Vault passphrase: ") -> str:
    if explicit:
        return explicit
    from_env = os.environ.get("ROUTEVAULT_PASSPHRASE")
    if from_env:
        return from_env
    return getpass.getpass(prompt_text)


def _resolve_kdf_iterations() -> int:
    raw = os.environ.get("ROUTEVAULT_KDF_ITERATIONS")
    if raw:
        return max(10_000, int(raw))
    return DEFAULT_KDF_ITERATIONS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="routevault",
        description=(
            "Local-first LLM provider router with per-model budgets, failover, "
            "and a leave-machine gate for API keys."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--home",
        default=None,
        help="Override RouteVault data directory (default: ~/.routevault or $ROUTEVAULT_HOME)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # routevault serve
    serve_p = subparsers.add_parser("serve", help="Start the local OpenAI-compatible HTTP proxy")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    serve_p.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    serve_p.add_argument(
        "--gate",
        choices=[m.value for m in GateMode],
        default=GateMode.ALLOWLIST.value,
        help="Outbound egress gate mode (default: allowlist)",
    )
    serve_p.add_argument(
        "--allow-providers",
        default="openai,anthropic,groq",
        help="Comma-separated providers permitted to pass the egress gate",
    )
    serve_p.add_argument(
        "--chain",
        default=None,
        help=(
            "Default failover chain of comma-separated 'provider/model' targets "
            "(e.g. openai/gpt-4o,anthropic/claude-3-5-sonnet-latest,groq/llama-3.1-8b-instant)"
        ),
    )
    serve_p.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-provider upstream timeout in seconds (default: 15.0)",
    )
    serve_p.add_argument(
        "--passphrase",
        default=None,
        help="Vault passphrase (prefer $ROUTEVAULT_PASSPHRASE or interactive prompt)",
    )
    serve_p.add_argument(
        "--stub",
        action="store_true",
        help="Run offline with deterministic local stub completions (never leaves machine)",
    )

    # routevault keys ...
    keys_p = subparsers.add_parser("keys", help="Manage local encrypted provider API keys")
    keys_sub = keys_p.add_subparsers(dest="keys_action", required=True)

    keys_add = keys_sub.add_parser("add", help="Encrypt and store an API key for a provider")
    keys_add.add_argument("provider", help="Provider identifier (openai, anthropic, groq)")
    keys_add.add_argument(
        "--key",
        default=None,
        help="API key value (omit to read interactively or with --stdin)",
    )
    keys_add.add_argument(
        "--stdin",
        action="store_true",
        help="Read the API key from standard input",
    )
    keys_add.add_argument("--passphrase", default=None, help="Vault encryption passphrase")

    keys_list = keys_sub.add_parser("list", help="List providers stored in the encrypted vault")
    keys_list.add_argument("--passphrase", default=None, help="Vault encryption passphrase")

    keys_rm = keys_sub.add_parser("remove", help="Remove a provider key from the encrypted vault")
    keys_rm.add_argument("provider", help="Provider identifier to remove")
    keys_rm.add_argument("--passphrase", default=None, help="Vault encryption passphrase")

    # routevault budget ...
    budget_p = subparsers.add_parser("budget", help="Configure and inspect spend caps")
    budget_sub = budget_p.add_subparsers(dest="budget_action", required=True)

    budget_set = budget_sub.add_parser("set", help="Set daily and/or monthly USD spend caps")
    budget_set.add_argument(
        "--provider",
        default="*",
        help="Provider scope such as 'openai', 'anthropic', 'groq', or '*' (default: *)",
    )
    budget_set.add_argument(
        "--model",
        default="*",
        help="Model scope such as 'gpt-4o' or '*' (default: *)",
    )
    budget_set.add_argument("--daily", type=float, default=None, help="Daily hard cap in USD")
    budget_set.add_argument("--monthly", type=float, default=None, help="Monthly hard cap in USD")
    budget_set.add_argument(
        "--soft-ratio",
        type=float,
        default=0.8,
        help="Soft cap ratio in (0, 1] triggering warnings/cutover (default: 0.8)",
    )
    budget_set.add_argument(
        "--fallback-model",
        default=None,
        help="Optional cheaper 'provider/model' target to cut over to on soft cap",
    )

    budget_status = budget_sub.add_parser("status", help="Show current spend and active caps")
    budget_status.add_argument("--json", action="store_true", help="Emit JSON summary")

    # routevault audit
    audit_p = subparsers.add_parser("audit", help="Inspect recent request audit log entries")
    audit_p.add_argument("--limit", type=int, default=20, help="Max rows to display (default: 20)")
    audit_p.add_argument("--json", action="store_true", help="Emit JSON records")

    dry_p = subparsers.add_parser(
        "dry-run",
        help="Inspect routing, budget, and gate decisions without network or key release",
    )
    dry_p.add_argument("--model", required=True, help="Requested model or alias")
    dry_p.add_argument(
        "--message",
        default="Dry-run inspection message",
        help="Sample user message for token/cost estimation",
    )
    dry_p.add_argument(
        "--gate",
        choices=[m.value for m in GateMode],
        default=GateMode.ALLOWLIST.value,
        help="Egress gate mode to evaluate (default: allowlist)",
    )
    dry_p.add_argument(
        "--allow-providers",
        default="openai,anthropic,groq",
        help="Comma-separated providers permitted by the egress gate",
    )
    dry_p.add_argument("--chain", default=None, help="Optional failover chain for model alias *")
    dry_p.add_argument("--timeout", type=float, default=15.0, help="Per-hop timeout seconds")
    dry_p.add_argument("--passphrase", default=None, help="Vault passphrase for key availability")
    dry_p.add_argument(
        "--stub",
        action="store_true",
        help="Evaluate as offline stub routing (no remote key required)",
    )
    dry_p.add_argument("--json", action="store_true", help="Emit JSON dry-run report")

    return parser


def build_router_from_args(args: argparse.Namespace, paths: RouteVaultPaths) -> RouteVaultRouter:
    vault = KeyVault(paths.vault_path, iterations=_resolve_kdf_iterations())
    ledger = SpendLedger(paths.ledger_path)

    allowed = {p.strip().lower() for p in str(args.allow_providers).split(",") if p.strip()}
    gate_mode = GateMode(str(args.gate))
    if args.stub and gate_mode == GateMode.ALLOWLIST:
        gate_mode = GateMode.LOCAL_ONLY

    gate = EgressGate(mode=gate_mode, allowed_providers=allowed)
    table = RoutingTable(default_timeout_seconds=float(args.timeout))

    if args.chain:
        targets = [
            ProviderTarget.parse(item, default_timeout=float(args.timeout))
            for item in str(args.chain).split(",")
            if item.strip()
        ]
        table.register("*", targets)

    passphrase = ""
    if not args.stub and vault.exists():
        passphrase = _resolve_passphrase(args.passphrase)

    return RouteVaultRouter(
        routing_table=table,
        vault=vault,
        gate=gate,
        ledger=ledger,
        passphrase=passphrase,
        stub_mode=bool(args.stub),
    )


def run_cli(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    paths = RouteVaultPaths.resolve(args.home)

    try:
        if args.command == "keys":
            vault = KeyVault(paths.vault_path, iterations=_resolve_kdf_iterations())
            if args.keys_action == "add":
                if args.key is not None:
                    secret_val = str(args.key)
                elif args.stdin:
                    secret_val = sys.stdin.read().strip()
                else:
                    secret_val = getpass.getpass(f"API key for {args.provider}: ")
                passphrase = _resolve_passphrase(args.passphrase)
                vault.set_key(args.provider, secret_val, passphrase)
                print(
                    f"Stored encrypted key for provider '{args.provider.strip().lower()}' "
                    f"in {paths.vault_path}"
                )
                return 0

            if args.keys_action == "list":
                if not vault.exists():
                    print("No vault initialized yet.")
                    return 0
                passphrase = _resolve_passphrase(args.passphrase)
                providers = vault.list_providers(passphrase)
                if not providers:
                    print("Vault is empty.")
                else:
                    for name in providers:
                        print(name)
                return 0

            if args.keys_action == "remove":
                passphrase = _resolve_passphrase(args.passphrase)
                removed = vault.remove_key(args.provider, passphrase)
                prov_name = args.provider.strip().lower()
                if removed:
                    print(f"Removed key for provider '{prov_name}'.")
                    return 0
                print(f"No key found for provider '{prov_name}'.", file=sys.stderr)
                return 1

        if args.command == "budget":
            ledger = SpendLedger(paths.ledger_path)
            if args.budget_action == "set":
                rule = ledger.upsert_budget(
                    BudgetRule(
                        scope_provider=args.provider,
                        scope_model=args.model,
                        daily_cap_usd=args.daily,
                        monthly_cap_usd=args.monthly,
                        soft_ratio=args.soft_ratio,
                        fallback_model=args.fallback_model,
                    )
                )
                parts = [f"scope={rule.scope_provider}/{rule.scope_model}"]
                if rule.daily_cap_usd is not None:
                    parts.append(f"daily=${rule.daily_cap_usd:.4f}")
                if rule.monthly_cap_usd is not None:
                    parts.append(f"monthly=${rule.monthly_cap_usd:.4f}")
                parts.append(f"soft_ratio={rule.soft_ratio:.2f}")
                if rule.fallback_model:
                    parts.append(f"fallback={rule.fallback_model}")
                print("Configured budget: " + ", ".join(parts))
                return 0

            if args.budget_action == "status":
                summary = ledger.get_spend_summary()
                if args.json:
                    print(json.dumps(summary, indent=2))
                    return 0
                print(
                    f"Daily spend:   ${summary['total_daily_spend_usd']:.6f}\n"
                    f"Monthly spend: ${summary['total_monthly_spend_usd']:.6f}"
                )
                if summary["budgets"]:
                    print("\nConfigured caps:")
                    for b in summary["budgets"]:
                        daily_s = (
                            f"${b['daily_cap_usd']:.4f}" if b["daily_cap_usd"] is not None else "-"
                        )
                        monthly_s = (
                            f"${b['monthly_cap_usd']:.4f}"
                            if b["monthly_cap_usd"] is not None
                            else "-"
                        )
                        fb_s = f" -> {b['fallback_model']}" if b["fallback_model"] else ""
                        print(
                            f"  {b['scope_provider']}/{b['scope_model']}: "
                            f"daily={daily_s}, monthly={monthly_s}, "
                            f"soft={b['soft_ratio']:.0%}{fb_s}"
                        )
                return 0

        if args.command == "audit":
            ledger = SpendLedger(paths.ledger_path)
            records = ledger.list_audit_records(limit=args.limit)
            if args.json:
                print(json.dumps([r.model_dump() for r in records], indent=2))
                return 0
            if not records:
                print("No audit entries recorded.")
                return 0
            for rec in records:
                egress_tag = "remote" if rec.left_machine else "local"
                print(
                    f"{rec.timestamp}  {rec.status:<14}  "
                    f"{rec.resolved_provider}/{rec.resolved_model:<26}  "
                    f"tokens={rec.total_tokens:<5}  cost=${rec.cost_usd:.6f}  "
                    f"egress={egress_tag}"
                )
            return 0

        if args.command == "dry-run":
            router = build_router_from_args(args, paths)
            request = ChatCompletionRequest(
                model=str(args.model),
                messages=[ChatMessage(role="user", content=str(args.message))],
            )
            report = router.inspect(request)
            if args.json:
                print(json.dumps(report.model_dump(), indent=2))
                return 0
            print(f"Requested model: {report.requested_model}")
            if report.selected_provider:
                print(
                    f"Selected hop: {report.selected_provider}/{report.selected_model} "
                    f"(budget={report.budget_status.value}, "
                    f"cutover={report.cutover_applied}, "
                    f"est_cost=${report.estimated_cost_usd:.6f}, "
                    f"leave_machine={report.would_leave_machine})"
                )
            if report.detail:
                print(f"Detail: {report.detail}")
            for hop in report.hops:
                key_state = (
                    "key=?"
                    if hop.key_available is None
                    else ("key=yes" if hop.key_available else "key=no")
                )
                print(
                    f"  [{hop.hop_index}] {hop.provider}/{hop.model} "
                    f"budget={hop.budget_status.value} gate={'ok' if hop.gate_allowed else 'deny'} "
                    f"{key_state} ready={hop.ready}"
                )
            return 0

        if args.command == "serve":
            router = build_router_from_args(args, paths)
            app = create_app(router)
            uvicorn.run(app, host=str(args.host), port=int(args.port), log_level="info")
            return 0

    except (RouteVaultError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return 1


def main() -> None:
    raise SystemExit(run_cli())


if __name__ == "__main__":
    main()
