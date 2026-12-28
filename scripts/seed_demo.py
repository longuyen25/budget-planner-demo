"""Generate synthetic sample_data CSVs and seed data/demo.duckdb."""
import calendar
import csv
import sys
import random
from datetime import date
from pathlib import Path

# Allow running from project root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

random.seed(42)  # same data every time it runs on a given day

BASE_DIR = Path(__file__).resolve().parent.parent
SAMPLE_DIR = BASE_DIR / "sample_data"
SAMPLE_DIR.mkdir(exist_ok=True)

ACCOUNTS = [
    {"plaid_account_id": "demo-chk-001", "name": "Demo Checking",    "type": "depository", "subtype": "checking",    "current_balance":  4200.00, "interest_rate": None,  "min_payment": None},
    {"plaid_account_id": "demo-sav-001", "name": "Demo Savings",     "type": "depository", "subtype": "savings",     "current_balance": 12500.00, "interest_rate": None,  "min_payment": None},
    {"plaid_account_id": "demo-cc-001",  "name": "Demo Visa",        "type": "credit",     "subtype": "credit card", "current_balance": -1340.00, "interest_rate": 0.2399, "min_payment": 35.0},
    {"plaid_account_id": "demo-cc-002",  "name": "Demo Mastercard",  "type": "credit",     "subtype": "credit card", "current_balance": -3820.00, "interest_rate": 0.1999, "min_payment": 85.0},
    {"plaid_account_id": "demo-cc-003",  "name": "Demo Store Card",  "type": "credit",     "subtype": "credit card", "current_balance":  -640.00, "interest_rate": 0.2699, "min_payment": 25.0},
]

PAYCHECK = 2600.00   # paid on the 1st and 15th

# (day of month, merchant, category, amount, +/- monthly variation, account)
MONTHLY_BILLS = [
    (1,  "Example Mortgage",     "Loan Payment",  1685.00, 0.00, "demo-chk-001"),
    (3,  "Netflix",              "Subscriptions",   15.49, 0.00, "demo-cc-001"),
    (5,  "AT&T Internet",        "Internet",        70.00, 0.00, "demo-chk-001"),
    (8,  "Demo Auto Loan",       "Loan Payment",   342.00, 0.00, "demo-chk-001"),
    (10, "City Water",           "Water",           58.00, 0.12, "demo-chk-001"),
    (12, "Spotify",              "Subscriptions",   11.99, 0.00, "demo-cc-001"),
    (16, "State Farm Insurance", "Insurance",      168.00, 0.00, "demo-chk-001"),
    (18, "ComEd Electric",       "Electric",       118.00, 0.18, "demo-chk-001"),
    (21, "Adobe",                "Subscriptions",   19.99, 0.00, "demo-cc-001"),
    (24, "National Gas Co",      "Electric",        74.00, 0.18, "demo-chk-001"),
]

# category: (merchants, purchases per month, lowest, highest)
EVERYDAY = {
    "Groceries":     (["Kroger", "Trader Joe's", "Aldi", "Costco", "Whole Foods"], 9, 32, 128),
    "Dining":        (["Chipotle", "Starbucks", "Panera Bread", "McDonald's", "Local Bistro"], 11, 7, 58),
    "Transport":     (["Shell Gas", "BP Gas", "Uber", "Metro Transit"], 6, 14, 56),
    "Shopping":      (["Amazon", "Target", "Best Buy", "Walmart", "Etsy"], 6, 16, 140),
    "Healthcare":    (["CVS Pharmacy", "Walgreens", "Dr. Smith Office"], 2, 12, 90),
    "Entertainment": (["AMC Theaters", "Steam", "Ticketmaster", "Barnes & Noble"], 3, 14, 75),
}

BUDGETS = [
    ("Groceries Budget",     "Groceries",     750),
    ("Dining Budget",        "Dining",        320),
    ("Transport Budget",     "Transport",     220),
    ("Shopping Budget",      "Shopping",      450),
    ("Healthcare Budget",    "Healthcare",    120),
    ("Entertainment Budget", "Entertainment", 150),
    ("Subscriptions Budget", "Subscriptions",  50),
    ("Electric Budget",      "Electric",      200),
]

CARDS = ["demo-cc-001", "demo-cc-002", "demo-cc-003", "demo-chk-001"]


def _recent_months(today: date, count: int = 13) -> list[date]:
    """First day of each of the last `count` months, oldest first."""
    months = []
    y, m = today.year, today.month
    for _ in range(count):
        months.append(date(y, m, 1))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return months[::-1]


def _generate_transactions() -> list[dict]:
    """A household that earns a little more than it spends: two paychecks, fixed
    bills on fixed days, and everyday spending on random days."""
    today = date.today()
    rows: list[tuple] = []  # (date, account, amount, merchant, category, is_income)

    for first in _recent_months(today):
        days = calendar.monthrange(first.year, first.month)[1]
        for payday in (1, 15):
            rows.append((first.replace(day=payday), "demo-chk-001", PAYCHECK,
                         "Employer Payroll", "Income", True))
        for day, merchant, category, amount, vary, account in MONTHLY_BILLS:
            rows.append((first.replace(day=day), account,
                         round(amount * random.uniform(1 - vary, 1 + vary), 2),
                         merchant, category, False))
        for category, (merchants, per_month, low, high) in EVERYDAY.items():
            for _ in range(per_month + random.randint(-1, 1)):
                rows.append((first.replace(day=random.randint(1, days)),
                             random.choices(CARDS, weights=[4, 3, 1, 3])[0],
                             round(random.uniform(low, high), 2),
                             random.choice(merchants), category, False))

    rows = sorted((r for r in rows if r[0] <= today), key=lambda r: r[0])
    return [{
        "plaid_transaction_id": f"demo-txn-{n:04d}",
        "account_plaid_id": account,
        "date": day.isoformat(),
        "amount": amount,
        "name": merchant,
        "merchant_name": merchant,
        "category_primary": category,
        "is_income": is_income,
        "is_transfer": False,
        "pending": day == today and not is_income,
    } for n, (day, account, amount, merchant, category, is_income) in enumerate(rows, 1)]


def write_csvs(txns: list[dict]) -> None:
    acct_fields = ["plaid_account_id", "name", "type", "subtype", "current_balance",
                   "interest_rate", "min_payment"]
    acct_path = SAMPLE_DIR / "accounts.csv"
    with open(acct_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=acct_fields, extrasaction="ignore")
        w.writeheader(); w.writerows(ACCOUNTS)

    txn_path = SAMPLE_DIR / "transactions.csv"
    with open(txn_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=txns[0].keys())
        w.writeheader(); w.writerows(txns)

    today = date.today()
    budget_rows = []
    for first in _recent_months(today):
        for name, cat, amount in BUDGETS:
            budget_rows.append({"name": name, "category": cat, "month": first.isoformat(), "amount": amount})

    bud_path = SAMPLE_DIR / "budgets.csv"
    with open(bud_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["name", "category", "month", "amount"])
        w.writeheader(); w.writerows(budget_rows)

    print(f"Wrote {len(ACCOUNTS)} accounts, {len(txns)} transactions, {len(budget_rows)} budgets to {SAMPLE_DIR}/")


def seed_demo_db(txns: list[dict]) -> None:
    from app.database.connection import Database
    from app.database.queries import (
        upsert_account, upsert_budget, upsert_transaction, save_setting
    )
    from app.database.schema import Account, Transaction, Budget
    from app import config

    db_path = config.DEMO_DB_PATH
    Path(db_path).unlink(missing_ok=True)
    db = Database(db_path)

    # Insert demo plaid item
    db.execute("""
        INSERT INTO plaid_items (item_id, institution_id, institution_name, access_token_enc)
        VALUES ('demo-item-001', 'demo-inst', 'Demo Bank', ?)
    """, [b"demo"])
    item_id = db.lastrowid("plaid_items")

    for a in ACCOUNTS:
        acct = Account(
            plaid_item_id=item_id,
            plaid_account_id=a["plaid_account_id"],
            name=a["name"],
            type=a["type"],
            subtype=a["subtype"],
            current_balance=a["current_balance"],
        )
        upsert_account(db, acct)
        if a["interest_rate"] is not None:
            acc_id = db.fetchone(
                "SELECT id FROM silver.accounts WHERE plaid_account_id = ?",
                [a["plaid_account_id"]]
            )[0]
            from app.database.queries import update_account_debt_info
            update_account_debt_info(db, acc_id, a["interest_rate"], a["min_payment"])

    # Build plaid_account_id → internal id map
    acc_id_map = {
        row[0]: row[1]
        for row in db.conn.execute(
            "SELECT plaid_account_id, id FROM silver.accounts"
        ).fetchall()
    }

    for row in txns:
        db_acc_id = acc_id_map.get(row["account_plaid_id"])
        if db_acc_id is None:
            continue
        t = Transaction(
            plaid_transaction_id=row["plaid_transaction_id"],
            account_id=db_acc_id,
            date=date.fromisoformat(row["date"]),
            amount=row["amount"],
            name=row["name"],
            merchant_name=row["merchant_name"],
            category_primary=row["category_primary"],
            is_income=row["is_income"],
            is_transfer=row["is_transfer"],
            pending=row["pending"],
        )
        upsert_transaction(db, t)

    today = date.today()
    for first in _recent_months(today):
        for name, cat, amount in BUDGETS:
            upsert_budget(db, Budget(name=name, category=cat, month=first, amount=amount))

    # Example goals and pay schedule, so every tab has something to show.
    save_setting(db, "first_run_complete", "true")
    save_setting(db, "emergency_fund_account", "Demo Savings")
    save_setting(db, "savings_goal_account", "Demo Savings")
    save_setting(db, "savings_goal_target", "15000")
    save_setting(db, "earner2_monthly_contribution", "900")
    save_setting(db, "earner2_monthly_income", "900")

    from app.pipeline.transform import TransformPipeline
    TransformPipeline().silver_to_gold(db)
    db.close()
    print(f"Seeded demo database at {db_path}")


if __name__ == "__main__":
    print("Generating synthetic data…")
    txns = _generate_transactions()
    write_csvs(txns)
    seed_demo_db(txns)
    print("Done. Run: python main.py --demo")
