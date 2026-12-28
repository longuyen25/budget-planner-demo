"""
Bank statement file parsers for OFX/QFX and CSV formats.

parse_file() is the single entry point: it dispatches to the correct parser based
on file extension. All parsers return a list of dicts with these keys:
    date        — datetime.date
    amount      — absolute float (positive for both debits and credits)
    name        — transaction description string
    is_income   — True if money came in (positive signed amount)
    is_transfer — True if the name matches the transfer regex or bank-specific rules
    raw_id      — stable SHA-256 hash of date|amount|name (used as source_id in bronze)
    category    — (optional) bank-supplied category string

Supported CSV formats (detected by column headers):
    Chase:         Transaction Date, Description, Amount, Category, Type
    Citi:          Date, Description, Debit, Credit
    Bank of America: Posted Date, Reference Number, Payee, Amount
    PNC:           Date, Description, Deposits, Withdrawals
    Wells Fargo:   headerless (positional: Date, Amount, *, *, Description)
    Generic:       Any CSV with Date + Amount + optional Description/Payee/Name

Transfer detection:
    Regex catches explicit transfer language. Conservative by design — "payment"
    alone is NOT flagged because it matches rent, subscriptions, etc. Chase's
    CSV "Payment" and "Transfer" category values are flagged explicitly.
"""
import hashlib
import re
from datetime import date, datetime
from pathlib import Path

import pandas as pd

# Unambiguous transfer patterns: inter-account moves, credit card payments from checking.
# Conservative — does NOT catch "payment" alone (too broad: rent, Netflix, etc.).
_TRANSFER_RE = re.compile(
    r'\b(transfer|xfer)\b'
    r'|credit card payment'
    r'|\bonline payment to\b'
    r'|\bonline transfer to\b'
    r'|\bautopay\b'
    r'|\bepay\b'
    r'|\bonline pmt\b'
    r'|\bcard online payment\b'
    r'|\bmc online pmt\b'
    r'|\bcredit crd epay\b'
    r'|\bbank of america payment\b'
    r'|\bsynchrony bank payment\b'
    r'|\bsyf paymnt\b'
    r'|\bauto pymt\b'
    r'|payment,? thank you'
    r'|payment - thank you'
    r'|online pymt-thank you'
    r'|online/mobile payment conf'
    r'|ba electronic payment'
    r'|electronic payment-thank you',
    re.IGNORECASE,
)


def _is_transfer_by_name(name: str) -> bool:
    # HSA transfers are reimbursement cash landing in checking for money already
    # spent out of pocket — real inflow, not a wash between the user's own
    # accounts, so exempt them from the generic "transfer" keyword match below.
    if "hsa transfer" in name.lower():
        return False
    return bool(_TRANSFER_RE.search(name))

try:
    import ofxparse
    _HAS_OFX = True
except ImportError:
    _HAS_OFX = False


def detect_bank(filepath: str) -> str | None:
    """Best-effort: return a lowercase bank keyword from filename or CSV column headers."""
    name = Path(filepath).stem.lower().replace("-", " ").replace("_", " ")
    keyword_map = [
        ("chase",          "chase"),
        ("citi",           "citi"),
        ("wellsfargo",     "wells fargo"),
        ("wells fargo",    "wells fargo"),
        ("wells",          "wells fargo"),
        ("bankofamerica",  "bank of america"),
        ("bank of america","bank of america"),
        ("bofa",           "bank of america"),
        ("pnc",            "pnc"),
        ("bestbuy",        "best buy"),
        ("best buy",       "best buy"),
        ("amazon",         "amazon"),
        ("paypal",         "paypal"),
    ]
    for token, bank in keyword_map:
        if token in name:
            return bank

    # Fall back to CSV column sniffing
    if Path(filepath).suffix.lower() == ".csv":
        try:
            df = _read_csv(filepath, nrows=1)
            cm = _col_map(df)
            if "transaction date" in cm:
                return "chase"
            if "debit" in cm and "credit" in cm:
                return "citi"
            if "posted date" in cm and "reference number" in cm:
                return "bank of america"
            if "deposits" in cm and "withdrawals" in cm:
                return "pnc"
        except Exception:
            pass
    return None


def extract_ofx_account_id(filepath: str) -> str | None:
    """Return the raw account ID string embedded in an OFX/QFX file, or None."""
    if not _HAS_OFX:
        return None
    try:
        with open(filepath, "rb") as f:
            ofx = ofxparse.OfxParser.parse(f)
        for acct in ofx.accounts:
            aid = getattr(acct, "account_id", None)
            if aid:
                return str(aid).strip()
    except Exception:
        pass
    return None


def parse_file(filepath: str) -> list[dict]:
    """Parse OFX/QFX/CSV/PDF. Returns list of dicts: date, amount, name, is_income, raw_id."""
    ext = Path(filepath).suffix.lower()
    if ext in (".ofx", ".qfx"):
        return _parse_ofx(filepath)
    elif ext == ".csv":
        return _parse_csv(filepath)
    elif ext == ".pdf":
        from app.analysis.pdf_parser import parse_pdf_transactions
        return parse_pdf_transactions(filepath)
    else:
        raise ValueError(f"Unsupported file type '{ext}'. Use .ofx, .qfx, .csv, or .pdf.")


# ── ID generation ─────────────────────────────────────────────────────────────

def _stable_id(row: dict) -> str:
    key = f"{row['date']}|{row['amount']:.2f}|{row['name']}"
    return "manual_" + hashlib.sha256(key.encode()).hexdigest()[:16]


def _make_row(txn_date, amount_signed: float, name: str, is_transfer: bool = False) -> dict:
    row = {
        "date": _to_date(txn_date),
        "amount": abs(amount_signed),
        "name": str(name).strip(),
        "is_income": amount_signed > 0,
        "is_transfer": is_transfer or _is_transfer_by_name(str(name)),
    }
    row["raw_id"] = _stable_id(row)
    return row


# ── OFX/QFX ──────────────────────────────────────────────────────────────────

def _parse_ofx(filepath: str) -> list[dict]:
    if not _HAS_OFX:
        raise ImportError("ofxparse is not installed — run: pip install ofxparse")
    with open(filepath, "rb") as f:
        ofx = ofxparse.OfxParser.parse(f)
    rows = []
    for acct in ofx.accounts:
        for txn in acct.statement.transactions:
            amount = float(txn.amount)
            name = (getattr(txn, "memo", "") or getattr(txn, "payee", "") or "").strip()
            txn_date = txn.date
            if isinstance(txn_date, datetime):
                txn_date = txn_date.date()
            rows.append(_make_row(txn_date, amount, name))
    return rows


# ── CSV ───────────────────────────────────────────────────────────────────────

def _read_csv(filepath: str, **kwargs) -> pd.DataFrame:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            return pd.read_csv(filepath, encoding=enc, **kwargs)
        except UnicodeDecodeError:
            continue
    return pd.read_csv(filepath, encoding="utf-8", errors="replace", **kwargs)


def _col_map(df: pd.DataFrame) -> dict[str, str]:
    return {c.lower().strip(): c for c in df.columns}


def _parse_csv(filepath: str) -> list[dict]:
    df = _read_csv(filepath)
    cm = _col_map(df)

    # Chase: Transaction Date, Post Date, Description, Category, Type, Amount
    if "transaction date" in cm:
        return _parse_chase(df, cm)
    # Citi: Date, Description, Debit, Credit  (or with Status prefix)
    if "debit" in cm and "credit" in cm:
        return _parse_citi(df, cm)
    # BofA: Posted Date, Reference Number, Payee, Address, Amount
    if "posted date" in cm and "reference number" in cm:
        return _parse_bofa(df, cm)
    # PNC: Date, Transaction, Description, Deposits, Withdrawals, Balance
    if "deposits" in cm and "withdrawals" in cm:
        return _parse_pnc(df, cm)
    # Generic with date + amount columns
    if "date" in cm and "amount" in cm:
        return _parse_generic(df, cm)
    # Wells Fargo: no header row (Date, Amount, *, *, Description)
    return _parse_wellsfargo_noheader(filepath)


def _parse_chase(df: pd.DataFrame, cm: dict) -> list[dict]:
    rows = []
    for _, r in df.iterrows():
        amt = _to_float(r[cm["amount"]])
        name = r.get(cm.get("description", ""), "")
        cat = ""
        if "category" in cm:
            cat = str(r[cm["category"]]).strip()
        is_transfer = cat.lower() in ("payment", "transfer")
        row = _make_row(r[cm["transaction date"]], amt, name, is_transfer=is_transfer)
        if cat and cat.lower() not in ("", "nan"):
            row["category"] = cat
        rows.append(row)
    return rows


def _parse_citi(df: pd.DataFrame, cm: dict) -> list[dict]:
    rows = []
    date_col = cm.get("date")
    if not date_col:
        return []
    for _, r in df.iterrows():
        debit = _to_float(r.get(cm.get("debit", ""), 0))
        credit = _to_float(r.get(cm.get("credit", ""), 0))
        amt_signed = credit if credit else -debit
        name = r.get(cm.get("description", ""), "")
        rows.append(_make_row(r[date_col], amt_signed, name))
    return rows


def _parse_bofa(df: pd.DataFrame, cm: dict) -> list[dict]:
    rows = []
    for _, r in df.iterrows():
        amt = _to_float(r[cm["amount"]])
        name = r.get(cm.get("payee", ""), "")
        rows.append(_make_row(r[cm["posted date"]], amt, name))
    return rows


def _parse_pnc(df: pd.DataFrame, cm: dict) -> list[dict]:
    rows = []
    for _, r in df.iterrows():
        deposits = _to_float(r.get(cm.get("deposits", ""), 0))
        withdrawals = _to_float(r.get(cm.get("withdrawals", ""), 0))
        amt_signed = deposits if deposits else -withdrawals
        name = r.get(cm.get("description", ""), "")
        rows.append(_make_row(r[cm["date"]], amt_signed, name))
    return rows


def _parse_wellsfargo_noheader(filepath: str) -> list[dict]:
    """WF exports: no header, columns = Date, Amount, *, *, Description"""
    df = _read_csv(filepath, header=None)
    if df.shape[1] < 2:
        raise ValueError(
            "Could not detect CSV format. Columns found: none recognizable.\n"
            "Expected headers containing 'date' and 'amount'."
        )
    rows = []
    for _, r in df.iterrows():
        try:
            name = str(r.iloc[4]).strip() if df.shape[1] >= 5 else ""
            rows.append(_make_row(r.iloc[0], _to_float(r.iloc[1]), name))
        except Exception:
            continue
    if not rows:
        raise ValueError(
            "Could not parse CSV. Check that the file is a valid bank export."
        )
    return rows


def _parse_generic(df: pd.DataFrame, cm: dict) -> list[dict]:
    name_col = next(
        (cm[k] for k in cm if k in ("description", "payee", "name", "memo", "narration")),
        None,
    )
    rows = []
    for _, r in df.iterrows():
        amt = _to_float(r[cm["amount"]])
        name = str(r[name_col]).strip() if name_col else ""
        rows.append(_make_row(r[cm["date"]], amt, name))
    return rows


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_date(val) -> date:
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    s = str(val).strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%d/%m/%Y", "%m-%d-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return datetime.fromisoformat(s[:10]).date()


def _to_float(val) -> float:
    if val is None:
        return 0.0
    try:
        if isinstance(val, float) and pd.isna(val):
            return 0.0
    except Exception:
        pass
    return float(str(val).replace(",", "").replace("$", "").strip() or 0)
