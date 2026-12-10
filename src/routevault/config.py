"""Filesystem layout and runtime paths for a local RouteVault home directory."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RouteVaultPaths:
    """Resolved paths under the RouteVault home directory."""

    home_dir: Path
    vault_path: Path
    ledger_path: Path

    @classmethod
    def resolve(cls, home: str | Path | None = None) -> RouteVaultPaths:
        raw_home = home or os.environ.get("ROUTEVAULT_HOME")
        base = Path(raw_home).expanduser().resolve() if raw_home else (Path.home() / ".routevault")
        return cls(
            home_dir=base,
            vault_path=base / "vault.enc.json",
            ledger_path=base / "ledger.sqlite3",
        )
