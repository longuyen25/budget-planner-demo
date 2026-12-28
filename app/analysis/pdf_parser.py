"""
PDF statement parser.
Extracts two things:
  1. CreditCardSummary — balance, APR, minimum payment (for Debt Payoff tab)
  2. Transactions — date/amount/description rows from statement text

Supported formats:
  - Credit cards: Chase, Citi, Best Buy/Citi, Amazon Synchrony (text-based)
  - Checking: Wells Fargo Everyday Checking (column-position based)
"""
import re
from dataclasses import dataclass
from datetime import datetime, date as date_type
from typing import Optional

try:
    import pdfplumber
    _HAS_PDF = True
except ImportError:
    _HAS_PDF = False


@dataclass
class PromoBalance:
    promo_balance: float
    promo_end_date: Optional[date_type]   # None = "until paid off", no deadline
    is_deferred_interest: bool            # True → retroactive interest charged on expiry
    description: str


@dataclass
class CreditCardSummary:
    last_four: Optional[str]
    new_balance: Optional[float]
    min_payment: Optional[float]
    apr: Optional[float]
    promos: list[PromoBalance] = None
    statement_date: Optional[date_type] = None   # closing date — used for latest-wins balance guard

    def __post_init__(self):
        if self.promos is None:
            self.promos = []

    def has_data(self) -> bool:
        return any(v is not None for v in [self.new_balance, self.min_payment, self.apr])


def parse_pdf_summary(filepath: str) -> Optional[CreditCardSummary]:
    """Extract balance/APR/min-payment/promos from a credit card PDF statement."""
    _require_pdf()
    text = _full_text(filepath)
    summary = _extract_summary(text)
    if summary:
        summary.promos = _extract_promos(text)
        summary.statement_date = _statement_closing_date(text)
    return summary


def _statement_closing_date(text: str) -> Optional[date_type]:
    """Best-effort statement closing date (last day of the detected closing month).

    Reuses _extract_stmt_year_month so back-dated statements can be ordered against
    each other; monthly granularity is enough for the latest-statement-wins guard.
    """
    try:
        import calendar
        year, month = _extract_stmt_year_month(text)
        last_day = calendar.monthrange(year, month)[1]
        return date_type(year, month, last_day)
    except Exception:
        return None


def classify_pdf(filepath: str) -> Optional[str]:
    """Return 'checking' or 'credit' for a PDF statement, or None if unknown.

    Uses the same format detectors the transaction parser uses, so a Wells Fargo /
    PNC checking statement is recognised as depository even though it may also yield
    a balance-like number that would otherwise look like a credit-card summary.
    """
    if not _HAS_PDF:
        return None
    try:
        text = _full_text(filepath)
    except Exception:
        return None
    # Specific depository product names / formats only — generic words like "checking
    # account" appear in credit-card fine print, so they are NOT used here.
    if (_is_wf_checking(text) or _is_pnc_checking(text)
            or re.search(r'everyday checking|interest checking|virtual wallet'
                         r'|wells fargo\s+(everyday|interest|prime|portfolio)', text, re.IGNORECASE)):
        return "checking"
    # A real credit-card balance/minimum-payment summary is a strong structural signal.
    summary = _extract_summary(text)
    if (summary and summary.new_balance is not None) or _is_wf_cc(text) \
            or re.search(r'\b(reflect|signature\s+visa|platinum\s+card)\b', text, re.IGNORECASE):
        return "credit"
    if summary and summary.has_data():
        return "credit"
    return None


# Ordered most-specific → most-generic. First match wins.
_CARD_PRODUCTS = [
    (r'freedom\s+unlimited', 'Chase Freedom Unlimited'),
    (r'chase\s+freedom|freedom\s+flex|freedom', 'Chase Freedom'),
    (r'sapphire\s+reserve', 'Chase Sapphire Reserve'),
    (r'sapphire\s+preferred', 'Chase Sapphire Preferred'),
    (r'sapphire', 'Chase Sapphire'),
    (r'united\s+(club|explorer|gateway|quest)|mileageplus|chase\.com/united', 'Chase United MileagePlus'),
    (r'ink\s+(business|preferred|cash|unlimited)|chase\s+ink', 'Chase Ink'),
    (r'amazon', 'Amazon'),
    (r'double\s*cash', 'Citi Double Cash'),
    (r'custom\s*cash', 'Citi Custom Cash'),
    (r'simplicity', 'Citi Simplicity'),
    (r'diamond\s*preferred', 'Citi Diamond Preferred'),
    (r'costco', 'Citi Costco'),
    (r'reflect', 'Wells Fargo Reflect'),
    (r'active\s*cash', 'Wells Fargo Active Cash'),
    (r'autograph', 'Wells Fargo Autograph'),
    (r'best\s*buy', 'Best Buy'),
    (r'quicksilver', 'Capital One Quicksilver'),
    (r'savor', 'Capital One Savor'),
    (r'venture', 'Capital One Venture'),
    (r'\bpaypal\b', 'PayPal'),
    (r'discover\s*it|\bdiscover\b', 'Discover'),
]


def detect_card_product(filepath: str) -> Optional[str]:
    """Best-effort product name for a credit-card statement (e.g. 'Chase Sapphire').

    Scans only the statement header (top of page 1), NOT the transaction list — otherwise
    a 'COSTCO'/'AMAZON' merchant in the charges would be mistaken for the card's name.
    """
    if not _HAS_PDF:
        return None
    try:
        with pdfplumber.open(filepath) as pdf:
            page1 = pdf.pages[0].extract_text() or ""
    except Exception:
        return None
    header = "\n".join(page1.split("\n")[:18])
    for pattern, name in _CARD_PRODUCTS:
        if re.search(pattern, header, re.IGNORECASE):
            return name
    return None


def parse_pdf_transactions(filepath: str) -> list[dict]:
    """Extract transaction rows from a PDF statement (best-effort)."""
    _require_pdf()
    try:
        with pdfplumber.open(filepath) as pdf:
            full_text = "\n".join(p.extract_text() or "" for p in pdf.pages)

        # Wells Fargo checking: column-position parser (amounts have no sign)
        if _is_wf_checking(full_text):
            stmt_year, stmt_month = _extract_stmt_year_month(full_text)
            return _parse_wf_checking_pdf(filepath, stmt_year, stmt_month)

        # Wells Fargo credit card: two-date + reference-number format
        if _is_wf_cc(full_text):
            stmt_year, stmt_month = _extract_stmt_year_month(full_text)
            return _parse_wf_cc_transactions(full_text, stmt_year, stmt_month)

        # PNC Virtual Wallet Spend (checking): section-based parser
        if _is_pnc_checking(full_text):
            stmt_year, stmt_month = _extract_stmt_year_month(full_text)
            return _parse_pnc_checking_transactions(full_text, stmt_year, stmt_month)

        # Primary: regex line parser (works for Chase, Citi, BBY, Amazon formats)
        rows = _parse_text_transactions(full_text)

        # Supplement with table-based extraction for formats that use real tables
        if not rows:
            with pdfplumber.open(filepath) as pdf:
                for page in pdf.pages:
                    for table in (page.extract_tables() or []):
                        rows.extend(_parse_table(table))

        return rows
    except Exception:
        return []


# ── Text extraction ────────────────────────────────────────────────────────────

def _full_text(filepath: str) -> str:
    with pdfplumber.open(filepath) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def _require_pdf():
    if not _HAS_PDF:
        raise ImportError("pdfplumber is not installed — run: pip install pdfplumber")


# ── Summary extraction ─────────────────────────────────────────────────────────

def _extract_summary(text: str) -> Optional[CreditCardSummary]:
    last_four  = _find_last_four(text)
    balance    = _find_amount(text, [
        r'new\s+balance[:\s]+\$?([\d,]+\.?\d*)',
        r'statement\s+balance[:\s]+\$?([\d,]+\.?\d*)',
        r'current\s+balance[:\s]+\$?([\d,]+\.?\d*)',
        r'balance\s+due[:\s]+\$?([\d,]+\.?\d*)',
        r'total\s+balance[:\s]+\$?([\d,]+\.?\d*)',
        r'New Balance[:\s]+\$?([\d,]+\.?\d*)',
    ])
    min_pay    = _find_amount(text, [
        r'minimum\s+payment\s+due[:\s]+\$?([\d,]+\.?\d*)',
        r'minimum\s+amount\s+due[:\s]+\$?([\d,]+\.?\d*)',
        r'total\s+minimum\s+payment\s+due[:\s]+\$?([\d,]+\.?\d*)',
        r'min(?:imum)?\s+payment[:\s]+\$?([\d,]+\.?\d*)',
        r'minimum\s+due[:\s]+\$?([\d,]+\.?\d*)',
    ])
    apr        = _find_rate(text, [
        r'purchase\s+apr[:\s]+([\d.]+)\s*%',
        r'standard\s+purchase\s+apr[:\s]+([\d.]+)\s*%',
        r'variable\s+apr[:\s]+([\d.]+)\s*%',
        r'standard\s+apr[:\s]+([\d.]+)\s*%',
        # Match lines like "REGULAR 27.74% (M)(V)" under PURCHASES section
        r'PURCHASES[\s\S]{0,120}?REGULAR\s+([\d.]+)%',
        r'Standard\s+Purch\s+([\d.]+)%',
        r'Purchases\s+N/A\s+([\d.]+)%',
        r'annual\s+percentage\s+rate[\s\S]{0,200}?([\d.]+)\s*%',
        r'\bapr\b[:\s]+([\d.]+)\s*%',
        r'REGULAR\s+([\d.]+)%',
    ])

    s = CreditCardSummary(last_four=last_four, new_balance=balance,
                          min_payment=min_pay, apr=apr)
    return s if s.has_data() else None


# ── Promotional balance extraction ────────────────────────────────────────────

def _parse_promo_date(s: str) -> Optional[date_type]:
    s = s.strip()
    m = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})$', s)
    if m:
        try:
            return date_type(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    m = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{2})$', s)
    if m:
        try:
            return date_type(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return None


def _extract_promos(text: str) -> list[PromoBalance]:
    """
    Extract promotional/deferred-interest balances from CC statement text.

    Handles:
      - BBY/Citi: "pay your promotional balance of $X in full by MM/DD/YY"
      - Amazon:   Promotional Purchase Summary table rows
    """
    today = date_type.today()
    raw: list[PromoBalance] = []

    # ── BBY/Citi generic: "promotional balance of $X in full by MM/DD/YY" ──────
    for m in re.finditer(
        r'promotional balance of \$?([\d,]+\.?\d*)\s+in full by\s+(\d{1,2}/\d{2}/\d{2,4})',
        text, re.IGNORECASE
    ):
        bal = _safe_float(m.group(1))
        end = _parse_promo_date(m.group(2))
        if bal and bal > 0:
            raw.append(PromoBalance(
                promo_balance=bal,
                promo_end_date=end,
                is_deferred_interest=True,
                description="Deferred Interest",
            ))

    # ── Amazon: deferred interest table rows ──────────────────────────────────
    # Format: MM/DD/YYYY  $orig/DEFERRED INTEREST WITH PAYMENT  $deferred  $remaining  MM/DD/YYYY
    for m in re.finditer(
        r'\d{2}/\d{2}/\d{4}\s+\$[\d,.]+/DEFERRED\s+INTEREST\s+WITH\s+PAYMENT'
        r'\s+\$[\d,.]+\s+\$([\d,.]+)\s+(\d{2}/\d{2}/\d{4})',
        text, re.IGNORECASE
    ):
        bal = _safe_float(m.group(1))
        end = _parse_promo_date(m.group(2))
        if bal and bal > 0 and end and end >= today:
            raw.append(PromoBalance(
                promo_balance=bal,
                promo_end_date=end,
                is_deferred_interest=True,
                description="Deferred Interest",
            ))

    # ── WF credit card: "0.00% ... $balance\nPROMOTIONAL RATE EXPIRES MM/DD/YY" ─
    # Appears in the Interest Charge Calculation table for 0% promo periods.
    # WF Reflect-style promos are NOT deferred interest — only remaining balance
    # accrues interest after expiry, no retroactive penalty.
    for m in re.finditer(
        r'0\.00%\s+\$[\d,.]+\s+\d+\s+\$[\d,.]+\s+\$([\d,.]+)\s*\n'
        r'\s*PROMOTIONAL RATE EXPIRES\s+(\d{1,2}/\d{1,2}/\d{2,4})',
        text, re.IGNORECASE
    ):
        bal = _safe_float(m.group(1))
        end = _parse_promo_date(m.group(2))
        if bal and bal > 0:
            raw.append(PromoBalance(
                promo_balance=bal,
                promo_end_date=end,
                is_deferred_interest=False,
                description="0% Promotional Rate",
            ))

    # ── Amazon: equal monthly payments 0% APR (no deadline) ──────────────────
    # Format: MM/DD/YYYY  $orig/N EQUAL MONTHLY PAYMENTS 0% APR  $0.00  $remaining  Until Paid Off
    for m in re.finditer(
        r'\d{2}/\d{2}/\d{4}\s+\$[\d,.]+/\d+\s+EQUAL\s+MONTHLY\s+PAYMENTS\s+0%\s+APR'
        r'\s+\$[\d,.]+\s+\$([\d,.]+)\s+Until\s+Paid\s+Off',
        text, re.IGNORECASE
    ):
        bal = _safe_float(m.group(1))
        if bal and bal > 0:
            raw.append(PromoBalance(
                promo_balance=bal,
                promo_end_date=None,
                is_deferred_interest=False,
                description="Equal Monthly Payments 0% APR",
            ))

    if not raw:
        return []

    # Consolidate: group by (end_date, is_deferred_interest, description) and sum balances
    from collections import defaultdict
    groups: dict[tuple, float] = defaultdict(float)
    for p in raw:
        groups[(p.promo_end_date, p.is_deferred_interest, p.description)] += p.promo_balance

    result = [
        PromoBalance(
            promo_balance=round(total, 2),
            promo_end_date=end_date,
            is_deferred_interest=is_deferred,
            description=desc,
        )
        for (end_date, is_deferred, desc), total in groups.items()
    ]
    # Sort: soonest deadline first, then no-deadline
    result.sort(key=lambda p: (p.promo_end_date is None, p.promo_end_date or date_type.max))
    return result


def _safe_float(s: str) -> Optional[float]:
    try:
        return float(re.sub(r'[$,\s]', '', s))
    except (ValueError, TypeError):
        return None


def _find_last_four(text: str) -> Optional[str]:
    for pattern in [
        r'account\s+(?:number\s+)?ending\s+in\s+(\d{4})',
        r'account\s+(?:number[:\s]+)?[x*•]+(\d{4})',
        r'card\s+ending\s+in\s+(\d{4})',
        r'ending\s+in[:\s]+(\d{4})',
        r'[x*•]{4,}\s*(\d{4})',
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            return m.group(1)
    return None


def _find_amount(text: str, patterns: list[str]) -> Optional[float]:
    for pattern in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
            # Accounting parentheses: (1,234.56) → negative → take abs for balances
            if raw.startswith('(') and raw.endswith(')'):
                raw = raw[1:-1]
            # Strip currency symbols, commas, spaces, and sign characters
            raw = re.sub(r'[$,\s]', '', raw).lstrip('-')
            try:
                v = float(raw)
                if v >= 0:
                    return v
            except ValueError:
                pass
    return None


def _find_rate(text: str, patterns: list[str]) -> Optional[float]:
    # Always returns APR as a percentage value (e.g. 27.74 means 27.74%).
    # The range guard rejects decimals (< 1.0) and implausible values (>= 50).
    for pattern in patterns:
        candidates = []
        for m in re.finditer(pattern, text, re.IGNORECASE | re.DOTALL):
            raw = m.group(1).strip().rstrip('%')
            try:
                v = float(raw)
                # If a PDF somehow encodes as decimal (0.2774), normalise to percent
                if 0 < v < 1.0:
                    v = round(v * 100, 4)
                if 1.0 <= v < 50.0:
                    candidates.append(v)
            except ValueError:
                pass
        if candidates:
            return candidates[0]
    return None


# ── Text-based transaction line parser ────────────────────────────────────────
#
# Handles these common formats found across Chase, Citi, Best Buy/Citi, Amazon:
#
#  Chase:    MM/DD MERCHANT NAME OR DESCRIPTION   -2,400.00
#  Citi:     MM/DD ONLINE PAYMENT, THANK YOU      -$273.11
#  BBY/Citi: MM/DD AUTOPAY PAYMENT ... REFERENCE  $ 200.00-
#  Interest: MM/DD INTEREST CHARGE ON PURCHASES   $95.73
#
# Sign convention in PDFs (opposite of CSV!):
#   Leading/trailing `-` → credit to account (payment) → is_income = True
#   No sign             → debit/purchase               → is_income = False

# Matches a transaction line: starts with MM/DD, ends with a dollar amount
_TXN_LINE = re.compile(
    r'^\s*(\d{2}/\d{2})'                    # MM/DD date
    r'\s+(.+?)'                              # description (lazy)
    r'\s+(-?\$?\s*[\d,]*\.\d{2,}-?)'        # amount (handles all formats)
    r'\s*$'
)

# Lines that look like amounts but aren't transactions (header/totals)
_SKIP_LINE = re.compile(
    r'^\s*(?:TOTAL\s+(?:FEES|INTEREST)|2\d{3}\s+Totals|Year-to-Date'
    r'|INTEREST CHARGE CALC|Trans(?:\.|action)\s+(?:Post\s+)?[Dd]ate'
    r'|Type\s+of\s+Balance|Page\s+\d+\s+of\s+\d+)',
    re.I
)


def _parse_text_transactions(text: str) -> list[dict]:
    from app.analysis.importer import _make_row, _to_float

    stmt_year, stmt_month = _extract_stmt_year_month(text)
    rows = []
    seen_ids: set[str] = set()

    for line in text.split('\n'):
        if _SKIP_LINE.match(line):
            continue

        m = _TXN_LINE.match(line)
        if not m:
            continue

        date_str = m.group(1)
        desc     = m.group(2).strip()
        amt_raw  = m.group(3).strip()

        # Detect payment/credit: amount ends with '-' (BBY) or starts with '-' (Chase/Citi)
        is_credit = amt_raw.endswith('-') or re.match(r'^-', amt_raw)

        # Clean amount: remove $, spaces, commas, and the sign character
        amt_clean = re.sub(r'[$,\s-]', '', amt_raw)
        try:
            amt = float(amt_clean)
        except ValueError:
            continue
        if amt == 0.0:
            continue

        # Infer full year: if transaction month is significantly after statement close,
        # it belongs to the prior year (e.g., Dec txn in a Jan statement)
        try:
            mm, dd = int(date_str[:2]), int(date_str[3:])
            year = stmt_year if mm <= stmt_month + 1 else stmt_year - 1
            txn_date = datetime(year, mm, dd).date()
        except (ValueError, OverflowError):
            continue

        # Strip trailing reference numbers (10+ chars containing at least one digit)
        desc = re.sub(r'\s+(?=[A-Z0-9]*[0-9])[A-Z0-9]{10,}\s*$', '', desc).strip()

        # In _make_row: amount_signed > 0 → income; < 0 → expense
        amount_signed = abs(amt) if is_credit else -abs(amt)
        row = _make_row(txn_date, amount_signed, desc)

        if row['raw_id'] not in seen_ids:
            seen_ids.add(row['raw_id'])
            rows.append(row)

    return rows


def _extract_stmt_year_month(text: str) -> tuple[int, int]:
    """Return (year, month) of the statement closing date."""
    today = date_type.today()

    # Use slash separator only — avoids false matches from phone numbers (hyphens)
    # Require valid month/day ranges
    dates4: list[tuple[int, int, int]] = []
    for m in re.finditer(r'(\d{1,2})/(\d{1,2})/(20\d{2})', text):
        mm, dd, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            dates4.append((mm, dd, yyyy))
    if dates4:
        best = max(dates4, key=lambda d: (d[2], d[0], d[1]))
        return best[2], best[0]

    dates2: list[tuple[int, int, int]] = []
    for m in re.finditer(r'(\d{1,2})/(\d{1,2})/(\d{2})\b', text):
        mm, dd, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31 and 20 <= yy <= 40:
            dates2.append((mm, dd, yy))
    if dates2:
        best = max(dates2, key=lambda d: (d[2], d[0], d[1]))
        return 2000 + best[2], best[0]

    # Last resort: find any 4-digit year in text (e.g. "April 2026")
    years = re.findall(r'\b(20\d{2})\b', text)
    if years:
        return int(max(years)), today.month

    return today.year, today.month


# ── PNC Virtual Wallet Spend (checking) parser ───────────────────────────────
#
# PNC statements use section headers to distinguish income from deductions.
# Transaction lines: MM/DD  amount  description  (amount before description).
# pdfplumber removes spaces between words in some columns ("DirectDeposit").
# Stop parsing at "Daily Balance Detail" to avoid picking up balance table rows.

_PNC_INCOME_STARTS = (
    'deposits and other additions',
    'other credits',
)
_PNC_EXPENSE_STARTS = (
    'online and electronic banking deductions',
    'checks and substitute checks',
    'atm and pnc bank deductions',
    'service charges and fees',
    'other deductions',
)
_PNC_CHECKING_TXN_RE = re.compile(r'^\s*(\d{2}/\d{2})\s+([\d,]+\.\d{2})\s+(.+)$')


def _is_pnc_checking(text: str) -> bool:
    return bool(re.search(r'Virtual\s+Wallet\s+Spend', text, re.IGNORECASE))


def _parse_pnc_checking_transactions(text: str, stmt_year: int, stmt_month: int) -> list[dict]:
    from app.analysis.importer import _make_row

    rows: list[dict] = []
    seen_ids: set[str] = set()
    current_is_income: Optional[bool] = None
    parsing = False

    for line in text.split('\n'):
        ll = line.lower().strip()

        if ll.startswith('daily balance detail'):
            break

        if any(ll.startswith(k) for k in _PNC_INCOME_STARTS):
            parsing = True
            current_is_income = True
            continue

        if any(ll.startswith(k) for k in _PNC_EXPENSE_STARTS):
            parsing = True
            current_is_income = False
            continue

        if not parsing or current_is_income is None:
            continue

        m = _PNC_CHECKING_TXN_RE.match(line)
        if not m:
            continue

        date_str = m.group(1)
        try:
            amt = float(m.group(2).replace(',', ''))
        except ValueError:
            continue
        if amt == 0.0:
            continue

        desc = m.group(3).strip()

        try:
            mm, dd = int(date_str[:2]), int(date_str[3:])
            year = stmt_year if mm <= stmt_month + 1 else stmt_year - 1
            txn_date = datetime(year, mm, dd).date()
        except (ValueError, OverflowError):
            continue

        amount_signed = abs(amt) if current_is_income else -abs(amt)
        row = _make_row(txn_date, amount_signed, desc)
        if row['raw_id'] not in seen_ids:
            seen_ids.add(row['raw_id'])
            rows.append(row)

    return rows


# ── Wells Fargo credit card statement parser ─────────────────────────────────
#
# WF CC PDFs use a 5-column transaction layout:
#   Card Ending | Trans Date | Post Date | Ref Number | Description | Credits | Charges
#
# In flattened text each line becomes:
#   MM/DD  MM/DD  REFNUMBER  DESCRIPTION  AMOUNT
# Amounts have no sign — the "Credits" vs "Charges" column is lost, so section
# headers ("Payments", "Purchases", etc.) are used to determine is_income.

_WF_CC_TXN_RE = re.compile(
    r'^\s*(\d{2}/\d{2})'       # trans date (card ending date)
    r'\s+\d{2}/\d{2}'          # post date (skip)
    r'\s+[A-Z0-9]{10,}'        # reference number (skip)
    r'\s+(.+?)'                 # description
    r'\s+([\d,]+\.\d{2})'      # amount (unsigned)
    r'\s*$',
    re.IGNORECASE
)
_WF_CC_SECTION_RE = re.compile(
    r'^\s*(Payments?|Purchases?|Fees?\s+Charged|Interest\s+Charged|'
    r'Cash\s+Advances?|Balance\s+Transfers?|Other\s+Credits?|Other\s+Charges?)\s*$',
    re.IGNORECASE
)
_WF_CC_CREDIT_SECTIONS = {'payments', 'payment', 'other credits', 'other credit'}


def _is_wf_cc(text: str) -> bool:
    return bool(re.search(r'^\d{2}/\d{2}\s+\d{2}/\d{2}\s+[A-Z0-9]{10,}', text, re.MULTILINE))


def _parse_wf_cc_transactions(text: str, stmt_year: int, stmt_month: int) -> list[dict]:
    from app.analysis.importer import _make_row

    rows: list[dict] = []
    seen_ids: set[str] = set()
    current_section = ''

    for line in text.split('\n'):
        sec_m = _WF_CC_SECTION_RE.match(line)
        if sec_m:
            current_section = sec_m.group(1).lower().strip()
            continue

        m = _WF_CC_TXN_RE.match(line)
        if not m:
            continue

        date_str = m.group(1)
        desc = m.group(2).strip()
        try:
            amt = float(m.group(3).replace(',', ''))
        except ValueError:
            continue
        if amt == 0.0:
            continue

        is_credit = current_section in _WF_CC_CREDIT_SECTIONS

        try:
            mm, dd = int(date_str[:2]), int(date_str[3:])
            year = stmt_year if mm <= stmt_month + 1 else stmt_year - 1
            txn_date = datetime(year, mm, dd).date()
        except (ValueError, OverflowError):
            continue

        amount_signed = abs(amt) if is_credit else -abs(amt)
        row = _make_row(txn_date, amount_signed, desc)
        if row['raw_id'] not in seen_ids:
            seen_ids.add(row['raw_id'])
            rows.append(row)

    return rows


# ── Wells Fargo checking statement parser ────────────────────────────────────
#
# WF Everyday Checking PDFs use a columnar layout:
#   Date | Check# | Description | Deposits/Additions | Withdrawals/Subtractions | Ending balance
#
# Amounts have no sign — column x-position determines income vs expense.
# Uses pdfplumber word extraction + x-coordinate thresholds.

_WF_DATE_RE = re.compile(r'^(\d{1,2})/(\d{1,2})$')
_WF_AMT_RE  = re.compile(r'^\d[\d,]*\.\d{2}$')
_WF_ADD_X_MAX = 450.0   # x0 below this → Deposits/Additions column
_WF_BAL_X_MIN = 530.0   # x0 above this → Ending balance column (skip)
_WF_PURCH_PREFIX = re.compile(r'^Purchase authorized on \d{1,2}/\d{1,2}\s+', re.IGNORECASE)


def _is_wf_checking(text: str) -> bool:
    return bool(re.search(r'Deposits/Additions', text))


def _parse_wf_checking_pdf(filepath: str, stmt_year: int, stmt_month: int) -> list[dict]:
    from app.analysis.importer import _make_row

    results: list[dict] = []
    seen_ids: set[str] = set()

    with pdfplumber.open(filepath) as pdf:
        for page in pdf.pages:
            words = page.extract_words()
            by_top: dict[int, list] = {}
            for w in words:
                by_top.setdefault(round(w['top']), []).append(w)

            for key in sorted(by_top):
                line_words = sorted(by_top[key], key=lambda w: w['x0'])
                if not line_words:
                    continue

                dm = _WF_DATE_RE.match(line_words[0]['text'])
                if not dm:
                    continue
                mm, dd = int(dm.group(1)), int(dm.group(2))
                if not (1 <= mm <= 12 and 1 <= dd <= 31):
                    continue

                # Find the first non-balance amount and its column
                txn_amt: Optional[float] = None
                is_income = False
                for w in line_words:
                    if not _WF_AMT_RE.match(w['text']):
                        continue
                    x0 = w['x0']
                    if x0 > _WF_BAL_X_MIN:
                        continue  # ending balance column
                    txn_amt = float(w['text'].replace(',', ''))
                    is_income = x0 < _WF_ADD_X_MAX
                    break

                if not txn_amt:
                    continue

                desc_words = [
                    w['text'] for w in line_words[1:]
                    if not _WF_AMT_RE.match(w['text'])
                ]
                desc = _WF_PURCH_PREFIX.sub('', ' '.join(desc_words)).strip()

                year = stmt_year if mm <= stmt_month + 1 else stmt_year - 1
                try:
                    txn_date = datetime(year, mm, dd).date()
                except (ValueError, OverflowError):
                    continue

                amount_signed = abs(txn_amt) if is_income else -abs(txn_amt)
                row = _make_row(txn_date, amount_signed, desc)
                if row['raw_id'] not in seen_ids:
                    seen_ids.add(row['raw_id'])
                    results.append(row)

    return results


# ── Table-based transaction extraction (fallback) ─────────────────────────────

def _parse_table(table: list) -> list[dict]:
    from app.analysis.importer import _make_row, _to_float, _to_date

    if not table or len(table) < 2:
        return []

    header = [str(c or "").lower().strip() for c in table[0]]

    date_col = _find_col(header, ("trans date", "date", "posted", "transaction date", "purchase date"))
    desc_col = _find_col(header, ("description", "merchant", "transaction", "activity", "details"))
    amt_col  = _find_col(header, ("amount", "charge", "debit", "credit"))

    if date_col is None or amt_col is None:
        return []

    rows = []
    for row in table[1:]:
        if not row:
            continue
        try:
            date_val = str(row[date_col] or "").strip()
            amt_val  = str(row[amt_col]  or "").strip()
            desc_val = str(row[desc_col] or "").strip() if desc_col is not None else ""
            if not date_val or not amt_val or not re.search(r'\d', date_val):
                continue
            amount = _to_float(amt_val)
            if amount == 0.0:
                continue
            rows.append(_make_row(_to_date(date_val), amount, desc_val))
        except Exception:
            continue
    return rows


def _find_col(header: list[str], keywords: tuple) -> Optional[int]:
    for keyword in keywords:
        for i, h in enumerate(header):
            if keyword in h:
                return i
    return None
