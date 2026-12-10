"""SQLite spend ledger, per-provider/model daily & monthly budget caps, and audit log."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from routevault.models import AuditRecord, BudgetCheckResult, BudgetRule, BudgetStatus

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS budgets (
    scope_provider TEXT NOT NULL,
    scope_model TEXT NOT NULL,
    daily_cap_usd REAL,
    monthly_cap_usd REAL,
    soft_ratio REAL NOT NULL DEFAULT 0.8,
    fallback_model TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope_provider, scope_model)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    request_id TEXT NOT NULL,
    requested_model TEXT NOT NULL,
    resolved_provider TEXT NOT NULL,
    resolved_model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    left_machine INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    failover_attempts INTEGER NOT NULL DEFAULT 0,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_provider_model ON audit_log(resolved_provider, resolved_model);
"""

BILLABLE_STATUSES = ("ok", "soft_degraded")


def _utc_bounds(now: datetime | None = None) -> tuple[str, str, str]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    now_iso = current.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    day_start = current.strftime("%Y-%m-%dT00:00:00Z")
    month_start = current.strftime("%Y-%m-01T00:00:00Z")
    return now_iso, day_start, month_start


def _normalize_scope(value: str) -> str:
    cleaned = value.strip()
    if cleaned == "*" or not cleaned:
        return "*"
    return cleaned.lower()


class SpendLedger:
    """SQLite-backed spend tracker, budget evaluator, and request audit trail."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            path_obj = Path(self.db_path)
            path_obj.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(path_obj.parent, 0o700)
        self._persistent_conn: sqlite3.Connection | None = None
        if self.db_path == ":memory:":
            self._persistent_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._persistent_conn.row_factory = sqlite3.Row
        self._initialize_schema()

    def _connect(self) -> contextlib.AbstractContextManager[sqlite3.Connection]:
        if self._persistent_conn is not None:
            return contextlib.nullcontext(self._persistent_conn)

        @contextlib.contextmanager
        def _managed() -> Any:
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()

        return _managed()

    def _initialize_schema(self) -> None:
        with self._connect() as conn:
            if self.db_path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
            conn.executescript(SCHEMA_SQL)
            conn.commit()
        if self.db_path != ":memory:":
            with contextlib.suppress(OSError):
                os.chmod(self.db_path, 0o600)

    def upsert_budget(self, rule: BudgetRule, now: datetime | None = None) -> BudgetRule:
        """Create or update a daily/monthly budget cap for a provider and/or model."""
        if rule.daily_cap_usd is None and rule.monthly_cap_usd is None:
            raise ValueError("At least one of daily_cap_usd or monthly_cap_usd must be set")

        norm_provider = _normalize_scope(rule.scope_provider)
        norm_model = _normalize_scope(rule.scope_model)
        normalized = BudgetRule(
            scope_provider=norm_provider,
            scope_model=norm_model,
            daily_cap_usd=rule.daily_cap_usd,
            monthly_cap_usd=rule.monthly_cap_usd,
            soft_ratio=rule.soft_ratio,
            fallback_model=rule.fallback_model.strip() if rule.fallback_model else None,
        )
        now_iso, _, _ = _utc_bounds(now)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budgets (
                    scope_provider, scope_model, daily_cap_usd, monthly_cap_usd,
                    soft_ratio, fallback_model, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_provider, scope_model) DO UPDATE SET
                    daily_cap_usd = excluded.daily_cap_usd,
                    monthly_cap_usd = excluded.monthly_cap_usd,
                    soft_ratio = excluded.soft_ratio,
                    fallback_model = excluded.fallback_model,
                    updated_at = excluded.updated_at
                """,
                (
                    normalized.scope_provider,
                    normalized.scope_model,
                    normalized.daily_cap_usd,
                    normalized.monthly_cap_usd,
                    normalized.soft_ratio,
                    normalized.fallback_model,
                    now_iso,
                ),
            )
            conn.commit()
        return normalized

    def list_budgets(self) -> list[BudgetRule]:
        """List all configured budget rules ordered by provider and model scope."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT scope_provider, scope_model, daily_cap_usd, monthly_cap_usd,
                       soft_ratio, fallback_model
                FROM budgets
                ORDER BY scope_provider ASC, scope_model ASC
                """
            ).fetchall()
        return [
            BudgetRule(
                scope_provider=row["scope_provider"],
                scope_model=row["scope_model"],
                daily_cap_usd=row["daily_cap_usd"],
                monthly_cap_usd=row["monthly_cap_usd"],
                soft_ratio=row["soft_ratio"],
                fallback_model=row["fallback_model"],
            )
            for row in rows
        ]

    def remove_budget(self, scope_provider: str, scope_model: str) -> bool:
        """Delete a budget rule. Returns True if a rule existed and was deleted."""
        norm_provider = _normalize_scope(scope_provider)
        norm_model = _normalize_scope(scope_model)
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM budgets WHERE scope_provider = ? AND scope_model = ?",
                (norm_provider, norm_model),
            )
            conn.commit()
            return cursor.rowcount > 0

    def get_scoped_spend(
        self,
        scope_provider: str = "*",
        scope_model: str = "*",
        now: datetime | None = None,
    ) -> tuple[float, float]:
        """Return (daily_spend_usd, monthly_spend_usd) for a given scope."""
        norm_provider = _normalize_scope(scope_provider)
        norm_model = _normalize_scope(scope_model)
        _, day_start, month_start = _utc_bounds(now)

        clauses = ["status IN (?, ?)"]
        params_base: list[Any] = [BILLABLE_STATUSES[0], BILLABLE_STATUSES[1]]
        if norm_provider != "*":
            clauses.append("LOWER(resolved_provider) = ?")
            params_base.append(norm_provider)
        if norm_model != "*":
            clauses.append("LOWER(resolved_model) = ?")
            params_base.append(norm_model)

        where_prefix = " AND ".join(clauses)
        with self._connect() as conn:
            daily_row = conn.execute(
                f"SELECT COALESCE(SUM(cost_usd), 0.0) AS spend FROM audit_log "
                f"WHERE {where_prefix} AND timestamp >= ?",
                [*params_base, day_start],
            ).fetchone()
            monthly_row = conn.execute(
                f"SELECT COALESCE(SUM(cost_usd), 0.0) AS spend FROM audit_log "
                f"WHERE {where_prefix} AND timestamp >= ?",
                [*params_base, month_start],
            ).fetchone()

        daily_val = round(float(daily_row["spend"]) if daily_row else 0.0, 8)
        monthly_val = round(float(monthly_row["spend"]) if monthly_row else 0.0, 8)
        return daily_val, monthly_val

    def check_budget(
        self,
        provider: str,
        model: str,
        estimated_cost_usd: float = 0.0,
        now: datetime | None = None,
    ) -> BudgetCheckResult:
        """Evaluate daily and monthly soft/hard spend caps from most specific to global."""
        norm_provider = provider.strip().lower()
        norm_model = model.strip().lower()
        exact_daily, exact_monthly = self.get_scoped_spend(norm_provider, norm_model, now=now)

        candidate_scopes = [
            (norm_provider, norm_model),
            (norm_provider, "*"),
            ("*", norm_model),
            ("*", "*"),
        ]
        # Deduplicate while preserving specificity order
        ordered_scopes = list(dict.fromkeys(candidate_scopes))

        with self._connect() as conn:
            placeholders = ",".join("(?, ?)" for _ in ordered_scopes)
            flat_params: list[str] = [item for pair in ordered_scopes for item in pair]
            rows = conn.execute(
                f"""
                SELECT scope_provider, scope_model, daily_cap_usd, monthly_cap_usd,
                       soft_ratio, fallback_model
                FROM budgets
                WHERE (scope_provider, scope_model) IN ({placeholders})
                """,
                flat_params,
            ).fetchall()

        rules_by_scope: dict[tuple[str, str], BudgetRule] = {
            (row["scope_provider"], row["scope_model"]): BudgetRule(
                scope_provider=row["scope_provider"],
                scope_model=row["scope_model"],
                daily_cap_usd=row["daily_cap_usd"],
                monthly_cap_usd=row["monthly_cap_usd"],
                soft_ratio=row["soft_ratio"],
                fallback_model=row["fallback_model"],
            )
            for row in rows
        }

        soft_result: BudgetCheckResult | None = None

        for scope_p, scope_m in ordered_scopes:
            rule = rules_by_scope.get((scope_p, scope_m))
            if rule is None:
                continue

            daily_spend, monthly_spend = self.get_scoped_spend(scope_p, scope_m, now=now)
            projected_daily = daily_spend + max(0.0, estimated_cost_usd)
            projected_monthly = monthly_spend + max(0.0, estimated_cost_usd)

            if rule.daily_cap_usd is not None and (
                daily_spend >= rule.daily_cap_usd or projected_daily > rule.daily_cap_usd
            ):
                return BudgetCheckResult(
                    status=BudgetStatus.HARD_STOP,
                    daily_spend_usd=daily_spend,
                    monthly_spend_usd=monthly_spend,
                    matched_provider=scope_p,
                    matched_model=scope_m,
                    triggered_period="daily",
                    cap_usd=rule.daily_cap_usd,
                    fallback_model=rule.fallback_model,
                )

            if rule.monthly_cap_usd is not None and (
                monthly_spend >= rule.monthly_cap_usd or projected_monthly > rule.monthly_cap_usd
            ):
                return BudgetCheckResult(
                    status=BudgetStatus.HARD_STOP,
                    daily_spend_usd=daily_spend,
                    monthly_spend_usd=monthly_spend,
                    matched_provider=scope_p,
                    matched_model=scope_m,
                    triggered_period="monthly",
                    cap_usd=rule.monthly_cap_usd,
                    fallback_model=rule.fallback_model,
                )

            if soft_result is None:
                if rule.daily_cap_usd is not None:
                    soft_daily = rule.daily_cap_usd * rule.soft_ratio
                    if daily_spend >= soft_daily or projected_daily >= soft_daily:
                        soft_result = BudgetCheckResult(
                            status=BudgetStatus.SOFT_STOP,
                            daily_spend_usd=daily_spend,
                            monthly_spend_usd=monthly_spend,
                            matched_provider=scope_p,
                            matched_model=scope_m,
                            triggered_period="daily",
                            cap_usd=rule.daily_cap_usd,
                            fallback_model=rule.fallback_model,
                        )
                if soft_result is None and rule.monthly_cap_usd is not None:
                    soft_monthly = rule.monthly_cap_usd * rule.soft_ratio
                    if monthly_spend >= soft_monthly or projected_monthly >= soft_monthly:
                        soft_result = BudgetCheckResult(
                            status=BudgetStatus.SOFT_STOP,
                            daily_spend_usd=daily_spend,
                            monthly_spend_usd=monthly_spend,
                            matched_provider=scope_p,
                            matched_model=scope_m,
                            triggered_period="monthly",
                            cap_usd=rule.monthly_cap_usd,
                            fallback_model=rule.fallback_model,
                        )

        if soft_result is not None:
            return soft_result

        return BudgetCheckResult(
            status=BudgetStatus.OK,
            daily_spend_usd=exact_daily,
            monthly_spend_usd=exact_monthly,
        )

    def record_audit(self, record: AuditRecord) -> int:
        """Persist an AuditRecord for a handled request and return its row ID."""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO audit_log (
                    timestamp, request_id, requested_model, resolved_provider, resolved_model,
                    prompt_tokens, completion_tokens, total_tokens, cost_usd, left_machine,
                    status, failover_attempts, detail
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.timestamp,
                    record.request_id,
                    record.requested_model,
                    record.resolved_provider,
                    record.resolved_model,
                    record.prompt_tokens,
                    record.completion_tokens,
                    record.total_tokens,
                    record.cost_usd,
                    1 if record.left_machine else 0,
                    record.status,
                    record.failover_attempts,
                    record.detail,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def list_audit_records(self, limit: int = 50) -> list[AuditRecord]:
        """Return recent audit log rows newest-first."""
        safe_limit = max(1, min(limit, 1000))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, request_id, requested_model, resolved_provider,
                       resolved_model, prompt_tokens, completion_tokens, total_tokens,
                       cost_usd, left_machine, status, failover_attempts, detail
                FROM audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [
            AuditRecord(
                id=int(row["id"]),
                timestamp=row["timestamp"],
                request_id=row["request_id"],
                requested_model=row["requested_model"],
                resolved_provider=row["resolved_provider"],
                resolved_model=row["resolved_model"],
                prompt_tokens=int(row["prompt_tokens"]),
                completion_tokens=int(row["completion_tokens"]),
                total_tokens=int(row["total_tokens"]),
                cost_usd=float(row["cost_usd"]),
                left_machine=bool(row["left_machine"]),
                status=row["status"],
                failover_attempts=int(row["failover_attempts"]),
                detail=row["detail"],
            )
            for row in rows
        ]

    def get_spend_summary(self, now: datetime | None = None) -> dict[str, Any]:
        """Return total and per-provider/model daily and monthly spend plus active budgets."""
        _, day_start, month_start = _utc_bounds(now)
        total_daily, total_monthly = self.get_scoped_spend("*", "*", now=now)

        with self._connect() as conn:
            breakdown_rows = conn.execute(
                """
                SELECT
                    resolved_provider AS provider,
                    resolved_model AS model,
                    COALESCE(SUM(CASE WHEN timestamp >= ? THEN cost_usd ELSE 0.0 END), 0.0)
                        AS daily_spend_usd,
                    COALESCE(SUM(cost_usd), 0.0) AS monthly_spend_usd,
                    COUNT(*) AS monthly_requests,
                    COALESCE(SUM(total_tokens), 0) AS monthly_tokens
                FROM audit_log
                WHERE status IN (?, ?) AND timestamp >= ?
                GROUP BY resolved_provider, resolved_model
                ORDER BY monthly_spend_usd DESC
                """,
                (day_start, BILLABLE_STATUSES[0], BILLABLE_STATUSES[1], month_start),
            ).fetchall()

        return {
            "total_daily_spend_usd": total_daily,
            "total_monthly_spend_usd": total_monthly,
            "by_model": [
                {
                    "provider": row["provider"],
                    "model": row["model"],
                    "daily_spend_usd": round(float(row["daily_spend_usd"]), 8),
                    "monthly_spend_usd": round(float(row["monthly_spend_usd"]), 8),
                    "monthly_requests": int(row["monthly_requests"]),
                    "monthly_tokens": int(row["monthly_tokens"]),
                }
                for row in breakdown_rows
            ],
            "budgets": [b.model_dump() for b in self.list_budgets()],
        }

    def close(self) -> None:
        if self._persistent_conn is not None:
            self._persistent_conn.close()
            self._persistent_conn = None
