"""
Bridges the `plaid` CLI (linked Items live in its own local config, not this app's
database) into the existing bronze -> silver -> gold pipeline.

The bronze/transform layer already has a 'plaid' source path (see
TransformPipeline._transactions_to_silver) that resolves accounts by
silver.accounts.plaid_account_id. This module:
  1. Points existing accounts at their Plaid account_id (they were created by
     folder_ingest with synthetic ids like "auto_wells_fargo_checking_wellsfargo").
  2. Creates accounts Plaid can see that folder_ingest never had (e.g. savings).
  3. Pulls transactions via `plaid transactions sync` (cursor-tracked by the CLI
     itself, not by us) and writes them into bronze.raw_transactions.

Run manually for now: `python -m app.analysis.plaid_sync`.
"""
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.analysis.categorizer import guess_category
from app.analysis.importer import _is_transfer_by_name
from app.database.connection import Database
from app.pipeline.transform import TransformPipeline
from app import config

# A packaged .app launched by double-clicking (LaunchServices) doesn't inherit
# the interactive shell's $PATH, so a bare "plaid" lookup that works fine from
# Terminal can silently fail there. Resolve once at import time, falling back
# to the common Homebrew install locations.
_PLAID_FALLBACKS = ["/opt/homebrew/bin/plaid", "/usr/local/bin/plaid"]


def _resolve_plaid_bin() -> str:
    found = shutil.which("plaid")
    if found:
        return found
    for candidate in _PLAID_FALLBACKS:
        if Path(candidate).is_file():
            return candidate
    raise FileNotFoundError(
        "plaid CLI not found on PATH or in " + ", ".join(_PLAID_FALLBACKS)
    )

# Plaid account_id -> existing silver.accounts.id, e.g. {"<plaid account id>": 1}
ACCOUNT_MAP: dict[str, int] = {}

# Accounts Plaid found that don't exist in silver.accounts yet, e.g.
# {"<plaid account id>": {"name": "Example Savings", "type": "depository", "subtype": "savings"}}
NEW_ACCOUNTS: dict[str, dict] = {}

# Aliases given to each linked bank in the plaid CLI, e.g. ["my-bank"]
ITEM_ALIASES: list[str] = []


def _run_cli(args: list[str]) -> list[dict]:
    """Run a `plaid ... -j` command and parse its newline-delimited JSON output."""
    result = subprocess.run(
        [_resolve_plaid_bin(), *args, "-j"], capture_output=True, text=True, check=True
    )
    return [json.loads(line) for line in result.stdout.strip().splitlines() if line.strip()]


def ensure_accounts_mapped(db: Database) -> None:
    for plaid_account_id, account_id in ACCOUNT_MAP.items():
        db.execute(
            "UPDATE silver.accounts SET plaid_account_id = ? WHERE id = ?",
            [plaid_account_id, account_id],
        )
    manual_item = db.fetchone("SELECT id FROM plaid_items WHERE item_id = '__manual__'")
    for plaid_account_id, meta in NEW_ACCOUNTS.items():
        if db.fetchone(
            "SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [plaid_account_id]
        ):
            continue
        db.execute("""
            INSERT INTO silver.accounts
                (plaid_item_id, plaid_account_id, name, type, subtype, last_updated)
            VALUES (?, ?, ?, ?, ?, now())
        """, [manual_item[0], plaid_account_id, meta["name"], meta["type"], meta["subtype"]])


def sync_balances(db: Database, alias: str) -> None:
    """Update current_balance/available_balance for every mapped account under one item.

    Plaid reports a credit card's balance as positive = amount owed, matching this
    schema's convention already, so no sign normalization needed here (unlike SimpleFIN).
    """
    pages = _run_cli(["item", "get", "--item", alias])
    for line in pages:
        if "diagnostic" in line:
            continue
        for acct in line.get("accounts", []):
            account_id = ACCOUNT_MAP.get(acct["account_id"])
            if account_id is None:
                continue
            balances = acct.get("balances", {})
            db.execute("""
                UPDATE silver.accounts
                SET current_balance = ?, available_balance = ?, last_updated = now()
                WHERE id = ?
            """, [balances.get("current"), balances.get("available"), account_id])


def _upsert_bronze(db: Database, txn: dict) -> None:
    payload = {
        "plaid_transaction_id": txn["transaction_id"],
        "date": txn["date"],
        "amount": abs(txn["amount"]),
        "name": txn["name"],
        "merchant_name": txn.get("merchant_name"),
        "category_primary": guess_category(txn["name"]),
        "category_detailed": None,
        "pending": txn.get("pending", False),
        "is_income": txn["amount"] < 0,
        "is_transfer": _is_transfer_by_name(txn["name"]),
        "notes": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    db.execute("""
        INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref)
        VALUES ('plaid', ?, ?, ?)
        ON CONFLICT (source, source_id) DO UPDATE SET raw_json = excluded.raw_json
    """, [txn["transaction_id"], json.dumps(payload), txn["account_id"]])


def sync_item_transactions(db: Database, alias: str) -> int:
    """Pull every page for one item. The CLI tracks its own cursor between runs."""
    total = 0
    while True:
        pages = _run_cli(["transactions", "sync", "--item", alias, "--limit", "1000"])
        truncated = False
        for line in pages:
            if "diagnostic" in line:
                truncated = truncated or line["diagnostic"].get("code") == "SYNC_TRUNCATED"
                continue
            for txn in line.get("added", []) + line.get("modified", []):
                _upsert_bronze(db, txn)
                total += 1
        if not truncated:
            break
    return total


def sync_all(db: Database | None = None) -> dict:
    """Sync every linked item. Pass an existing Database to reuse an open connection
    (e.g. the PyQt app's self.db); otherwise opens its own for standalone/CLI use.

    A single item's failure (network hiccup, Plaid outage, CLI error) doesn't stop
    the others — its error is captured in the result dict instead of raised.
    """
    owns_db = db is None
    if owns_db:
        db = Database(config.DB_PATH)
    ensure_accounts_mapped(db)
    results = {}
    for alias in ITEM_ALIASES:
        try:
            results[alias] = sync_item_transactions(db, alias)
            sync_balances(db, alias)
        except Exception as exc:
            results[alias] = f"error: {exc}"
    TransformPipeline().run(db)
    return results


if __name__ == "__main__":
    print(sync_all())
