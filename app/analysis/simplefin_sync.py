"""
Bridges SimpleFIN (a second aggregator, used for accounts Plaid couldn't connect) into the same bronze -> silver -> gold
pipeline plaid_sync.py feeds.

Unlike Plaid, SimpleFIN account ids aren't stored on silver.accounts anywhere -
there's no plaid_account_id equivalent - so this maps them to our internal integer
account ids directly in ACCOUNT_MAP (fill in via list_accounts() once accounts are
linked in the SimpleFIN Bridge dashboard) and writes bronze rows the same way
CSV/OFX imports do: account_ref = the internal id, source != 'plaid'.

Run manually for now:
    .venv/bin/python -m app.analysis.simplefin_sync           # after filling ACCOUNT_MAP
    .venv/bin/python -m app.analysis.simplefin_sync --list    # discover account ids first
"""
import json
import os
import sys
import time
from datetime import datetime, timezone

# Without an explicit start-date, SimpleFIN's default lookback window has proven
# too short in practice - real, already-posted transactions (e.g. a paycheck
# posted days earlier) were silently missing from sync_all() until a wider
# window was requested explicitly. 35 days covers a full monthly cycle with
# margin; re-syncing the same transactions is a no-op via the (source, source_id)
# ON CONFLICT dedup in _upsert_bronze.
_LOOKBACK_SECONDS = 35 * 86400

import requests
from dotenv import load_dotenv

from app.analysis.categorizer import guess_category
from app.analysis.importer import _is_transfer_by_name
from app.database.connection import Database
from app.pipeline.transform import TransformPipeline
from app import config

load_dotenv(config.BASE_DIR / ".env")

# SimpleFIN account id -> existing silver.accounts.id.
# Fill in from --list, e.g. {"ACT-<id>": 1}
ACCOUNT_MAP: dict[str, int] = {}

# SimpleFIN accounts with no existing silver.accounts row - created on first sync, e.g.
# {"ACT-<id>": {"name": "Example Savings", "type": "depository", "subtype": "savings"}}
NEW_ACCOUNTS: dict[str, dict] = {}


def _access_url() -> str:
    url = os.environ.get("SIMPLEFIN_ACCESS_URL")
    if not url:
        raise RuntimeError(
            "SIMPLEFIN_ACCESS_URL not set - run scripts/simplefin_claim.py first"
        )
    return url


def _fetch_accounts(start_date: int | None = None) -> dict:
    params = {"version": "2"}
    if start_date:
        params["start-date"] = start_date
    resp = requests.get(f"{_access_url()}/accounts", params=params)
    resp.raise_for_status()
    return resp.json()


def list_accounts() -> None:
    """Print every linked SimpleFIN account with its id, so ACCOUNT_MAP can be filled in."""
    data = _fetch_accounts()
    for acct in data.get("accounts", []):
        print(f"{acct['id']:20s} {acct.get('name', ''):35s} "
              f"balance={acct.get('balance')}  org={acct.get('org', {}).get('name')}")
    for err in data.get("errors", []):
        print("ERROR:", err)


def _upsert_bronze(db: Database, account_id: int, txn: dict) -> None:
    # SimpleFIN: positive amount = money in, negative = money out (opposite of Plaid).
    amount = float(txn["amount"])
    payload = {
        "plaid_transaction_id": f"simplefin_{txn['id']}",
        "date": datetime.fromtimestamp(txn["posted"], tz=timezone.utc).date().isoformat(),
        "amount": abs(amount),
        "name": txn.get("description") or txn.get("payee") or "Unknown",
        "merchant_name": txn.get("payee"),
        "category_primary": guess_category(txn.get("description") or ""),
        "category_detailed": None,
        "pending": txn.get("pending", False),
        "is_income": amount > 0,
        "is_transfer": _is_transfer_by_name(txn.get("description") or ""),
        "notes": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    db.execute("""
        INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref)
        VALUES ('simplefin', ?, ?, ?)
        ON CONFLICT (source, source_id) DO UPDATE SET raw_json = excluded.raw_json
    """, [f"simplefin_{txn['id']}", json.dumps(payload), str(account_id)])


def _sync_balance(db: Database, account_id: int, acct: dict) -> None:
    """SimpleFIN reports a credit card's balance as negative (a liability); this
    schema stores it as positive (amount owed), same convention Plaid already uses.
    Depository (checking/savings) balances pass through unchanged."""
    raw_balance = acct.get("balance")
    if raw_balance is None:
        return
    balance = float(raw_balance)
    acct_type = db.fetchone("SELECT type FROM silver.accounts WHERE id = ?", [account_id])
    if acct_type and acct_type[0] in ("credit", "loan"):
        balance = abs(balance)
    db.execute(
        "UPDATE silver.accounts SET current_balance = ?, last_updated = now() WHERE id = ?",
        [balance, account_id],
    )


def _ensure_new_accounts(db: Database) -> dict[str, int]:
    """Create silver.accounts rows for NEW_ACCOUNTS not yet in the database.
    Returns {simplefin_account_id: internal_account_id} for all of them, keyed
    by a synthetic plaid_account_id (sf_<id>) so re-runs find the existing row."""
    manual_item = db.fetchone("SELECT id FROM plaid_items WHERE item_id = '__manual__'")
    created = {}
    for sf_id, meta in NEW_ACCOUNTS.items():
        synthetic_id = f"sf_{sf_id}"
        existing = db.fetchone(
            "SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [synthetic_id]
        )
        if existing:
            created[sf_id] = existing[0]
            continue
        db.execute("""
            INSERT INTO silver.accounts
                (plaid_item_id, plaid_account_id, name, type, subtype, last_updated)
            VALUES (?, ?, ?, ?, ?, now())
        """, [manual_item[0], synthetic_id, meta["name"], meta["type"], meta["subtype"]])
        new_id = db.fetchone("SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [synthetic_id])
        created[sf_id] = new_id[0]
    return created


def sync_all(db: Database | None = None) -> dict:
    if not ACCOUNT_MAP and not NEW_ACCOUNTS:
        raise RuntimeError(
            "ACCOUNT_MAP and NEW_ACCOUNTS are both empty - run "
            "`python -m app.analysis.simplefin_sync --list` and fill in the mapping first"
        )
    owns_db = db is None
    if owns_db:
        db = Database(config.DB_PATH)

    full_map = dict(ACCOUNT_MAP)
    full_map.update(_ensure_new_accounts(db))

    data = _fetch_accounts(start_date=int(time.time()) - _LOOKBACK_SECONDS)
    results = {}
    for acct in data.get("accounts", []):
        sf_id = acct["id"]
        account_id = full_map.get(sf_id)
        if account_id is None:
            results[sf_id] = "unmapped - not in ACCOUNT_MAP/NEW_ACCOUNTS"
            continue
        txns = acct.get("transactions", [])
        for txn in txns:
            _upsert_bronze(db, account_id, txn)
        results[sf_id] = len(txns)
        _sync_balance(db, account_id, acct)

    TransformPipeline().run(db)
    return results


if __name__ == "__main__":
    if "--list" in sys.argv:
        list_accounts()
    else:
        print(sync_all())
