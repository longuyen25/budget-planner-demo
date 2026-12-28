"""
Headless, zero-interaction statement ingestion for the simplified debt-focus build.

This is a Qt-free lift of the proven account-recognition + bronze-import logic in
app/analysis/auto_importer.py (which is a PyQt QThread). The Streamlit Statements page
calls scan_folder() on load and on a "Rescan" button — no background thread, no dialogs.

Differences from the production AutoImporter:
  - When account recognition fails, instead of recording the file 'pending' and emitting a
    needs_assignment signal (which pops a dialog), we AUTO-CREATE the account from the
    statement's own metadata (PDF last-4/balance, OFX account id, or bank from the filename).
  - Credit-card balances/APR/promos are applied with a LATEST-STATEMENT-WINS guard so a
    back-dated statement imported after a newer one can't revert your current balance.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from app.config import STATEMENTS_DIR
from app.analysis.importer import parse_file, detect_bank, extract_ofx_account_id
from app.analysis.categorizer import normalize, guess_category
from app.database.schema import Account
from app.database.queries import (
    get_active_accounts, get_file_account_mapping, save_file_account_mapping,
    is_file_imported, record_imported_file, upsert_account, ensure_institution,
    update_account_debt_info, save_account_promos,
)
from app.pipeline.transform import TransformPipeline

_SUPPORTED = {".ofx", ".qfx", ".csv", ".pdf"}

# ── Filename normalisation (duplicated from auto_importer to stay Qt-free) ─────
_DATE_RE   = re.compile(r'\b\d{2,8}\b')
_LETDIG_RE = re.compile(r'([a-z])(\d)|(\d)([a-z])')
_MONTH_RE  = re.compile(
    r'\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|'
    r'jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b',
    re.IGNORECASE,
)
_FILLER_RE = re.compile(
    r'\b(statement|stmt|export|download|transactions?|activity|history|'
    r'account|acct|summary|report)\b',
    re.IGNORECASE,
)
_SEP_RE = re.compile(r'[\s_-]+')


def filename_key(filepath: str) -> str:
    """Normalise a filename to a stable lookup key (dates/months/filler stripped)."""
    stem = Path(filepath).stem.lower()
    stem = re.sub(r'\(\d+\)|\bcopy\b', '', stem)   # drop "(2)"/"copy" duplicate-download suffixes
    stem = _SEP_RE.sub(' ', stem)
    stem = _LETDIG_RE.sub(r'\1\3 \2\4', stem)
    stem = _MONTH_RE.sub('', stem)
    stem = _FILLER_RE.sub('', stem)
    stem = _DATE_RE.sub('', stem)
    return _SEP_RE.sub(' ', stem).strip()


def content_key(filepath: str) -> str:
    """Stable format key for files whose filename carries no bank info (WF headerless CSV)."""
    if Path(filepath).suffix.lower() != ".csv":
        return ""
    try:
        import pandas as pd
        df = pd.read_csv(filepath, header=None, nrows=3)
        if df.shape[1] == 5:
            first_cell = str(df.iloc[0, 0]).strip()
            if re.match(r'^\d{1,2}/\d{1,2}/\d{4}$', first_cell):
                return "wf_csv_noheader"
    except Exception:
        pass
    return ""


@dataclass
class IngestReport:
    folder: str
    imported: list = field(default_factory=list)         # {filename, account, count}
    created_accounts: list = field(default_factory=list) # account labels created this run
    failed: list = field(default_factory=list)           # (filename, error)
    total_new_txns: int = 0

    @property
    def files_imported(self) -> int:
        return len(self.imported)


# ── Public entry point ────────────────────────────────────────────────────────

def scan_folder(db, folder: Optional[str] = None) -> IngestReport:
    """Create the statements folder if missing, import every new file, run the pipeline once."""
    base = Path(folder) if folder else Path(STATEMENTS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    report = IngestReport(folder=str(base))

    files = sorted(p for p in base.iterdir() if p.is_file() and p.suffix.lower() in _SUPPORTED)
    any_imported = False
    for fp in files:
        path = str(fp)
        if is_file_imported(db, path):
            continue
        try:
            if _process_file(db, path, report):
                any_imported = True
        except Exception as exc:  # never let one bad file stop the batch
            record_imported_file(db, path, None, 0, "error")
            report.failed.append((fp.name, str(exc)))

    if any_imported:
        TransformPipeline().run(db)
    return report


# ── Per-file processing ───────────────────────────────────────────────────────

def _process_file(db, filepath: str, report: IngestReport) -> bool:
    name = Path(filepath).name
    is_pdf = Path(filepath).suffix.lower() == ".pdf"

    summary = None
    kind = None
    if is_pdf:
        from app.analysis.pdf_parser import parse_pdf_summary, parse_pdf_transactions, classify_pdf
        try:
            summary = parse_pdf_summary(filepath)
        except Exception:
            summary = None
        try:
            kind = classify_pdf(filepath)   # 'checking' | 'credit' | None
        except Exception:
            kind = None
        rows = parse_pdf_transactions(filepath)
    else:
        rows = parse_file(filepath)

    # Recognise, or auto-create from statement metadata. `kind` keeps a bank's checking
    # and card statements (same filename pattern) from collapsing into one account.
    account_id = _guess_account(db, filepath, summary, kind)
    created = False
    if account_id is None:
        account_id, label = _auto_create_account(db, filepath, summary, kind)
        created = True
        report.created_accounts.append(label)

    # Latest-statement-wins balance/APR/promo application (credit cards only).
    if summary is not None and summary.has_data() and kind != "checking":
        _apply_cc_summary_guarded(db, account_id, summary)

    source = Path(filepath).suffix.lower().lstrip(".")
    count = _import_rows(db, rows, account_id, source=source)
    record_imported_file(db, filepath, account_id, count)
    # Only learn the filename→account mapping when there's no last-4 (last-4 cards are
    # matched by their number instead, so a shared filename pattern can't merge them).
    if not _extract_last4(filepath, summary):
        _save_learned_mapping(db, filepath, account_id, kind)

    label = _account_label(db, account_id)
    report.imported.append({"filename": name, "account": label, "count": count, "created": created})
    report.total_new_txns += count
    return True


# ── Account recognition (three-tier, lifted from AutoImporter._guess_account) ──

def _guess_account(db, filepath: str, summary=None, kind: Optional[str] = None) -> Optional[int]:
    df = get_active_accounts(db)
    if df.empty:
        return None

    # 1. Last-4 fingerprint is the strongest identifier — try it FIRST so a bank's multiple
    # cards (which often share one filename pattern, e.g. "...statements...") never collapse
    # into a single account via the filename mapping. A detectable last-4 with no match means
    # a new card → return None to auto-create; do NOT fall through to the filename mapping.
    last4 = _extract_last4(filepath, summary)
    if last4:
        name_mask = df["name"].str.contains(last4, na=False)
        official_mask = df.get("official_name", df["name"]).str.contains(last4, na=False)
        by_last4 = df[name_mask | official_mask]
        if len(by_last4) == 1:
            return int(by_last4.iloc[0]["id"])
        return None

    # 2. No last-4 (e.g. a checking statement): learned kind-aware filename mapping.
    key = _recognition_key(filepath, kind)
    mapped_id = get_file_account_mapping(db, key) if key else None
    if mapped_id is not None and (df["id"] == mapped_id).any():
        return int(mapped_id)

    # 3. Institution + account type. Only reuse an existing account on a positive bank
    # signal, and only one whose type matches this statement's kind — so a bank's checking
    # statement never lands on its credit card (and vice-versa). No match → auto-create.
    bank = detect_bank(filepath)
    if not bank:
        return None
    candidates = df[df["institution_name"].str.lower().str.contains(bank.split()[0], na=False)]
    if kind == "checking":
        candidates = candidates[candidates["type"].str.lower().isin(["depository", "manual"])]
    elif kind == "credit":
        candidates = candidates[candidates["type"].str.lower() == "credit"]
    if len(candidates) == 1:
        return int(candidates.iloc[0]["id"])
    return None


def _recognition_key(filepath: str, kind: Optional[str]) -> str:
    """Learned-mapping key that separates a bank's checking vs card statements."""
    base = filename_key(filepath) or content_key(filepath)
    if base and kind:
        return f"{base}|{kind}"
    return base


def _extract_last4(filepath: str, summary=None) -> Optional[str]:
    ext = Path(filepath).suffix.lower()
    if ext in (".ofx", ".qfx"):
        acct_id = extract_ofx_account_id(filepath)
        if acct_id and len(acct_id) >= 4:
            return acct_id[-4:]
    elif ext == ".pdf" and summary is not None and summary.last_four:
        return summary.last_four
    return None


# ── Auto-create account from statement metadata (the zero-interaction key) ─────

def _auto_create_account(db, filepath: str, summary=None, kind: Optional[str] = None) -> tuple[int, str]:
    """Create a silver.accounts row inferred from the statement itself.

    `kind` ('checking' | 'credit' | None) comes from the PDF classifier and is the
    authoritative checking-vs-credit signal (a WF/PNC checking statement can yield a
    balance-like number that would otherwise read as a card).
    """
    bank = detect_bank(filepath)
    institution = _title_bank(bank) if bank else "Manual Import"
    stem = Path(filepath).stem.lower()

    if kind == "checking" or "check" in stem:
        acct_type, subtype = "depository", "checking"
    elif "saving" in stem:
        acct_type, subtype = "depository", "savings"
    elif kind == "credit" or (summary and summary.has_data()) or any(
        k in stem for k in ("credit", "card", "visa", "mastercard")):
        acct_type, subtype = "credit", "credit card"
    else:
        acct_type, subtype = "manual", None

    last4 = _extract_last4(filepath, summary)
    label_type = "Credit Card" if acct_type == "credit" else (subtype.title() if subtype else "Account")

    # Prefer the actual card product name read from the statement ("Chase Sapphire", etc.).
    product = None
    if acct_type == "credit" and Path(filepath).suffix.lower() == ".pdf":
        try:
            from app.analysis.pdf_parser import detect_card_product
            product = detect_card_product(filepath)
        except Exception:
            product = None

    if product:
        name = product
    elif institution != "Manual Import":
        base = institution
        # Avoid redundant names like "Mybank Card Credit Card" / "Mybank Checking Checking".
        name = base if any(w in base.lower() for w in label_type.lower().split()) else f"{base} {label_type}".strip()
    elif last4:
        # Unknown bank but a real card/account number — keep the name clean.
        name = label_type
    else:
        fk = filename_key(filepath)
        name = f"{fk.title()} {label_type}".strip() if fk and _looks_like_name(fk) else label_type
    if last4:
        name = f"{name} ····{last4}"

    # Stable account key: last-4 (when known) consolidates a card's many statements into
    # one account regardless of filename scheme; otherwise fall back to the filename key.
    slug_src = f"{institution}_{label_type}_{last4 or filename_key(filepath) or Path(filepath).stem}"
    pa_id = "auto_" + re.sub(r"[^a-z0-9]+", "_", slug_src.lower()).strip("_")

    existing = db.fetchone("SELECT id FROM silver.accounts WHERE plaid_account_id = ?", [pa_id])
    if existing:
        return int(existing[0]), name

    item_id = ensure_institution(db, institution)
    account_id = upsert_account(db, Account(
        plaid_item_id=item_id,
        plaid_account_id=pa_id,
        name=name,
        type=acct_type,
        subtype=subtype,
    ))
    return account_id, name


def _title_bank(bank: str) -> str:
    specials = {"pnc": "PNC", "bofa": "Bank of America"}
    return specials.get(bank, bank.title())


def _looks_like_name(fk: str) -> bool:
    """True if a filename key reads like a real name, not a UUID/hex/date fragment."""
    if not fk or len(fk) < 3:
        return False
    compact = fk.replace(" ", "")
    if sum(c.isdigit() for c in compact) / max(1, len(compact)) > 0.2:
        return False
    tokens = fk.split()
    hexish = sum(1 for t in tokens if t and all(c in "0123456789abcdef" for c in t))
    if tokens and hexish / len(tokens) > 0.5:
        return False
    return True


# ── CC summary application with latest-statement-wins guard ────────────────────

def _apply_cc_summary_guarded(db, account_id: int, summary) -> None:
    """Apply balance/APR/min/promos only when this statement is the newest seen.

    Production's _apply_cc_balance always overwrites and stamps balance_as_of=today,
    so an older back-statement imported later corrupts the current balance. Here we
    compare the statement's closing date to the stored balance_as_of and skip stale ones.
    """
    stmt_date = summary.statement_date or date.today()
    row = db.fetchone("SELECT balance_as_of FROM silver.accounts WHERE id = ?", [account_id])
    stored = row[0] if row else None
    if stored is not None and stmt_date < stored:
        return  # an older statement — don't let it revert newer data

    if summary.new_balance is not None:
        balance = abs(summary.new_balance)
        if 0 < balance < 1_000_000:
            db.execute(
                "UPDATE silver.accounts SET current_balance = ?, "
                "type = CASE WHEN type = 'manual' THEN 'credit' ELSE type END, "
                "balance_as_of = ?, last_updated = now() WHERE id = ?",
                [balance, stmt_date, account_id],
            )

    apr_decimal = None
    if summary.apr is not None and 0 < summary.apr <= 50:
        apr_decimal = round(summary.apr / 100.0, 6)
    min_pay = None
    if summary.min_payment is not None and 0 <= summary.min_payment < 100_000:
        min_pay = round(summary.min_payment, 2)
    if apr_decimal is not None or min_pay is not None:
        existing = db.fetchone(
            "SELECT interest_rate, min_payment FROM silver.accounts WHERE id = ?", [account_id]
        )
        final_apr = apr_decimal if apr_decimal is not None else (existing[0] if existing else None)
        final_mp = min_pay if min_pay is not None else (existing[1] if existing else None)
        update_account_debt_info(db, account_id, final_apr or 0.0, final_mp or 0.0)

    if summary.promos:
        save_account_promos(db, account_id, summary.promos)


# ── Bronze import (lifted from AutoImporter._import_rows) ──────────────────────

def _import_rows(db, rows: list[dict], account_id: int, source: str = "import") -> int:
    """Write parsed rows to bronze.raw_transactions. Returns count of new rows."""
    raw_ids = [r["raw_id"] for r in rows]
    if not raw_ids:
        return 0
    placeholders = ",".join("?" * len(raw_ids))
    existing_df = db.df(
        f"SELECT source_id FROM bronze.raw_transactions "
        f"WHERE source = ? AND source_id IN ({placeholders})",
        [source] + raw_ids,
    )
    existing = set(existing_df["source_id"].tolist())

    count = 0
    for row in rows:
        raw_id = row["raw_id"]
        if raw_id in existing:
            continue
        raw_json = json.dumps({
            "plaid_transaction_id": raw_id,
            "date": str(row["date"]),
            "amount": float(row["amount"]),
            "name": str(row["name"]),
            "is_income": bool(row.get("is_income", False)),
            "is_transfer": bool(row.get("is_transfer", False)),
            "category_primary": normalize(row["category"]) if row.get("category") else guess_category(str(row.get("name", ""))),
        })
        db.execute(
            "INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (source, source_id) DO NOTHING",
            [source, raw_id, raw_json, str(account_id)],
        )
        count += 1
    return count


def _save_learned_mapping(db, filepath: str, account_id: int, kind: Optional[str] = None) -> None:
    save_file_account_mapping(db, _recognition_key(filepath, kind), account_id)


def _account_label(db, account_id: int) -> str:
    row = db.fetchone(
        "SELECT a.name, p.institution_name FROM silver.accounts a "
        "JOIN plaid_items p ON a.plaid_item_id = p.id WHERE a.id = ?",
        [account_id],
    )
    if row:
        inst, nm = row[1], row[0]
        return f"{inst} {nm}" if inst and inst not in nm else nm
    return "Unknown Account"
