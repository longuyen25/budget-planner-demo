"""
Background file watcher and batch importer for bank statement files.

AutoImporter is a QThread that:
  1. Scans ~/Documents/bank_statements/ on startup for new files not yet in
     imported_files, parses them, and writes transaction rows to bronze.
  2. Watches the same directory for new files dropped in while the app is running.
  3. Runs TransformPipeline.run() once per batch (not once per file) to propagate
     bronze → silver → gold efficiently.
  4. Emits PyQt signals so the UI can show new-transaction counts, prompt the
     user to assign an account when auto-detection fails, or display credit card
     summary data from PDF statements.

Account auto-detection (three-tier heuristic, tried in order):
  1. Learned filename mapping — if this filename pattern was previously assigned
     by the user, reuse that assignment.
  2. Last-4-digit fingerprint — OFX/QFX files embed the account number; PDFs
     may have a last-4 in the summary. Match against account names.
  3. Institution name + subtype keywords — bank name from filename/CSV headers,
     "checking"/"savings"/"credit" keywords narrow down candidates.

Bronze-first write path:
    parse_file() → rows → bronze.raw_transactions (source='csv'|'ofx'|'pdf')
    → TransformPipeline.run() (once per batch) → silver → gold

force_update behaviour:
    Normal import: DO NOTHING on conflict (existing bronze row preserved).
    Re-scan/re-sync: DO UPDATE SET raw_json = ..., ingested_at = now() so
    updated statement files replace stale bronze rows before the pipeline re-runs.
"""
import json
import queue
import re
import time
from pathlib import Path

import duckdb
from PyQt6.QtCore import QThread, pyqtSignal

from app.analysis.categorizer import normalize, guess_category
from app.analysis.importer import parse_file, detect_bank, extract_ofx_account_id
from app.database.queries import (
    get_active_accounts,
    is_file_imported, record_imported_file,
    save_file_account_mapping, get_file_account_mapping,
)
from app.pipeline.transform import TransformPipeline

_SUPPORTED = {".ofx", ".qfx", ".csv", ".pdf"}

_DATE_RE      = re.compile(r'\b\d{2,8}\b')   # any standalone number (dates, years, months)
_LETDIG_RE    = re.compile(r'([a-z])(\d)|(\d)([a-z])')  # split letter/digit junctions
_MONTH_RE   = re.compile(
    r'\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|'
    r'jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b',
    re.IGNORECASE,
)
_FILLER_RE  = re.compile(
    r'\b(statement|stmt|export|download|transactions?|activity|history|'
    r'account|acct|summary|report)\b',
    re.IGNORECASE,
)
_SEP_RE     = re.compile(r'[\s_-]+')


def content_key(filepath: str) -> str:
    """Return a stable format-based key for files whose filename carries no bank info.

    Wells Fargo exports CSVs with date-only names like '040626.csv'.  filename_key()
    strips all digits and returns '', so the learned mapping is never saved.  This
    function detects the WF headerless-5-column format by inspecting the first row
    and returns a fixed key so all such files share one learned account mapping.
    """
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


def filename_key(filepath: str) -> str:
    """Normalise a filename to a stable lookup key.

    Strips dates, month names, and generic filler words so that
    "040626 WellsFargo.pdf" and "WellsFargo_April2025_Statement.pdf"
    both produce the key "wellsfargo".
    """
    stem = Path(filepath).stem.lower()
    stem = _SEP_RE.sub(' ', stem)           # underscores/dashes → spaces
    stem = _LETDIG_RE.sub(r'\1\3 \2\4', stem)  # "april2025" → "april 2025"
    stem = _MONTH_RE.sub('', stem)
    stem = _FILLER_RE.sub('', stem)
    stem = _DATE_RE.sub('', stem)
    return _SEP_RE.sub(' ', stem).strip()


class _FileHandler:
    """Watchdog event handler — puts new file paths onto a queue."""
    def __init__(self, q: queue.Queue):
        self._q = q

    # watchdog calls these methods on the handler object
    def dispatch(self, event):
        if event.is_directory:
            return
        path = getattr(event, "dest_path", None) or getattr(event, "src_path", "")
        if Path(path).suffix.lower() in _SUPPORTED:
            # Small delay so the file is fully written before we read it
            time.sleep(0.5)
            self._q.put(path)

    # Satisfy watchdog's EventHandler protocol
    def on_any_event(self, event):
        self.dispatch(event)


class AutoImporter(QThread):
    """Startup scan + live watch of the statements folder.

    Lifecycle:
        1. run() is called by QThread machinery when start() is invoked.
        2. _scan() processes any files not yet in imported_files.
        3. _replay_pending() re-emits needs_assignment for any 'pending' files
           from a prior run so the UI can prompt the user again.
        4. A watchdog Observer watches the directory for new files and puts
           their paths onto self._queue.
        5. The main loop drains self._queue until stop() is called (on app exit).
    """

    # Emitted when transactions are successfully auto-imported
    new_transactions = pyqtSignal(int, str)   # count, label ("Chase Checking")
    # Emitted when we can't identify the account — UI should open ImportDialog
    needs_assignment = pyqtSignal(str)         # absolute filepath
    # Emitted when a PDF has credit card summary data to review (ambiguous/unmatched)
    credit_card_summary = pyqtSignal(str, object)  # filepath, CreditCardSummary
    # Emitted when CC balance was auto-applied via last4 match (no dialog needed)
    balance_auto_applied = pyqtSignal(str, float)  # account_label, balance
    # General status messages
    status_message = pyqtSignal(str)
    # Emitted after a triggered rescan finishes; account_id=0 means global rescan
    rescan_complete = pyqtSignal(int)

    def __init__(self, db_path: str, scan_dir: Path, parent=None):
        super().__init__(parent)
        self.db_path = db_path
        self.scan_dir = scan_dir
        self._queue: queue.Queue = queue.Queue()
        self._running = True

    def stop(self) -> None:
        self._running = False

    def request_rescan(self) -> None:
        """Trigger a global re-scan (thread-safe via queue)."""
        self._queue.put(("__rescan__", 0))

    def request_account_resync(self, account_id: int) -> None:
        """Re-process only files belonging to one account (thread-safe via queue)."""
        self._queue.put(("__rescan__", account_id))

    # ── Main thread loop ──────────────────────────────────────────────────────

    def run(self) -> None:
        # Each QThread gets its own DuckDB connection
        conn = duckdb.connect(self.db_path)
        db = self._wrap(conn)

        self.scan_dir.mkdir(parents=True, exist_ok=True)

        # Keep file→account mappings current after any filename_key logic changes
        self._resync_filename_mappings(db)

        # Startup: process any files not yet seen
        self._scan(db)
        self._backfill_categories(db)

        # Notify about files that still need assignment after retry
        self._replay_pending(db)

        # Start filesystem watcher
        try:
            from watchdog.observers import Observer
            handler = _FileHandler(self._queue)
            observer = Observer()
            observer.schedule(handler, str(self.scan_dir), recursive=False)
            observer.start()
            watching = True
        except Exception as exc:
            self.status_message.emit(f"File watcher unavailable: {exc}")
            watching = False

        # Drain the queue until stop() is called
        while self._running:
            try:
                item = self._queue.get(timeout=0.5)
                if isinstance(item, tuple) and item[0] == "__rescan__":
                    _, account_id = item
                    self._do_rescan(db, account_id)
                else:
                    result = self._process(db, item)
                    if result is not None:
                        filepath, count, label = result
                        TransformPipeline().run(db)
                        self._backfill_categories(db)
                        if count:
                            self.new_transactions.emit(count, label)
                        self.status_message.emit(
                            f"Auto-imported {count} transaction{'s' if count != 1 else ''} "
                            f"from {Path(filepath).name} → {label}"
                        )
            except queue.Empty:
                pass
            except Exception as exc:
                self.status_message.emit(f"Auto-import error: {exc}")

        if watching:
            observer.stop()
            observer.join(timeout=3.0)
        conn.close()

    # ── Category backfill ─────────────────────────────────────────────────────

    def _backfill_categories(self, db) -> None:
        """Assign guess_category() to silver transactions that have no category."""
        df = db.df(
            "SELECT id, name FROM silver.transactions "
            "WHERE category_primary IS NULL AND user_category IS NULL",
        )
        if df.empty:
            return
        updates = [
            (cat, int(row.id))
            for row in df.itertuples()
            if (cat := guess_category(str(row.name or "")))
        ]
        for cat, tid in updates:
            db.execute(
                "UPDATE silver.transactions SET category_primary = ? WHERE id = ?",
                [cat, tid],
            )

    # ── Scan / process ────────────────────────────────────────────────────────

    def _do_rescan(self, db, account_id: int) -> None:
        """Reset imported-file records (in the worker thread) then re-scan."""
        from app.database.queries import (
            reset_imported_file_statuses, reset_account_file_statuses,
        )
        if account_id:
            count = reset_account_file_statuses(db, account_id)
            self.status_message.emit(f"Re-processing {count} file(s) for account…")
        else:
            count = reset_imported_file_statuses(db)
            self.status_message.emit(f"Re-processing {count} statement file(s)…")
        self._scan(db, force_update=True)
        self._backfill_categories(db)
        self._replay_pending(db)
        self.rescan_complete.emit(account_id)

    def _scan(self, db, force_update: bool = False) -> None:
        """Process all unimported files in the scan directory as one batch.

        Results are collected first, then TransformPipeline.run() is called
        exactly once so gold tables are refreshed after the full batch — not
        after each individual file.
        """
        files = sorted(self.scan_dir.glob("*"))
        new_files = [f for f in files if f.suffix.lower() in _SUPPORTED and not is_file_imported(db, str(f))]
        if new_files:
            self.status_message.emit(f"Scanning {len(new_files)} new statement file(s)…")

        batch = []  # [(filepath, count, label)]
        for f in new_files:
            if not self._running:
                return
            try:
                result = self._process(db, str(f), force_update=force_update, emit_signal=False)
                if result is not None:
                    batch.append(result)
            except Exception as exc:
                self.status_message.emit(f"Skipped {f.name}: {exc}")

        if batch:
            TransformPipeline().run(db)
            for filepath, count, label in batch:
                if count:
                    self.new_transactions.emit(count, label)
                self.status_message.emit(
                    f"{'Re-imported' if force_update else 'Auto-imported'} "
                    f"{count} transaction{'s' if count != 1 else ''} "
                    f"from {Path(filepath).name} → {label}"
                )

    def _resync_filename_mappings(self, db) -> None:
        """Re-derive filename_key for all successfully-imported files.

        Keeps file_account_mappings accurate after any filename_key logic
        changes across app versions so learned assignments are never lost.
        """
        from app.database.queries import save_file_account_mapping
        df = db.df(
            "SELECT filepath, account_id FROM imported_files "
            "WHERE status = 'imported' AND account_id IS NOT NULL"
        )
        for row in df.itertuples():
            key = filename_key(row.filepath)
            if key:
                try:
                    save_file_account_mapping(db, key, int(row.account_id))
                except Exception:
                    pass

    def _replay_pending(self, db) -> None:
        """Re-process files stuck in 'pending' state before prompting the user.

        Three-step retry per file:
          1. Retry _guess_account — a learned mapping may now resolve the account.
             If successful, import silently and mark imported.
          2. Check if all transactions are already in silver (imported via dialog
             previously). If so, mark imported without prompting.
          3. Only emit needs_assignment if both checks fail.
        """
        from app.database.queries import get_pending_import_files, record_imported_file
        for filepath in get_pending_import_files(db):
            if not Path(filepath).exists():
                continue

            # Step 1: retry account detection
            account_id = self._guess_account(db, filepath)
            if account_id is not None and Path(filepath).suffix.lower() != ".pdf":
                try:
                    source = Path(filepath).suffix.lower().lstrip(".")
                    rows = parse_file(filepath)
                    count = self._import_rows(db, rows, account_id, source=source)
                    record_imported_file(db, filepath, account_id, count)
                    self._save_learned_mapping(db, filepath, account_id)
                    TransformPipeline().run(db)
                    self._backfill_categories(db)
                    label = self._account_label(db, account_id)
                    if count:
                        self.new_transactions.emit(count, label)
                    continue
                except Exception:
                    pass

            # Step 2: any transactions already in silver → mark imported silently
            if Path(filepath).suffix.lower() != ".pdf":
                try:
                    rows = parse_file(filepath)
                    if not rows:
                        record_imported_file(db, filepath, None, 0, "imported")
                        continue
                    ids = [r["raw_id"] for r in rows]
                    placeholders = ",".join("?" * len(ids))
                    existing = db.df(
                        f"SELECT plaid_transaction_id, account_id "
                        f"FROM silver.transactions "
                        f"WHERE plaid_transaction_id IN ({placeholders})",
                        ids,
                    )
                    if len(existing) > 0:
                        # Learn the account so future same-format files are auto-mapped
                        acct_id = int(existing["account_id"].iloc[0]) if not existing.empty else None
                        if acct_id:
                            self._save_learned_mapping(db, filepath, acct_id)
                        record_imported_file(db, filepath, acct_id, len(existing), "imported")
                        continue
                except Exception:
                    pass

            # Step 3: genuinely needs user input
            self.needs_assignment.emit(filepath)

    def _process(self, db, filepath: str, force_update: bool = False,
                 emit_signal: bool = True) -> tuple | None:
        """Write file rows to bronze. Returns (filepath, bronze_count, label) or None.

        emit_signal=False suppresses needs_assignment so callers can batch all
        pending files through _replay_pending instead of double-emitting them.
        """
        if is_file_imported(db, filepath):
            return None

        if Path(filepath).suffix.lower() == ".pdf":
            return self._process_pdf(db, filepath, force_update=force_update,
                                     emit_signal=emit_signal)

        try:
            rows = parse_file(filepath)
        except Exception as exc:
            record_imported_file(db, filepath, None, 0, "error")
            self.status_message.emit(f"Could not parse {Path(filepath).name}: {exc}")
            return None

        account_id = self._guess_account(db, filepath)
        if account_id is None:
            if not force_update:
                record_imported_file(db, filepath, None, 0, "pending")
                if emit_signal:
                    self.needs_assignment.emit(filepath)
            return None

        source = Path(filepath).suffix.lower().lstrip(".")
        count = self._import_rows(db, rows, account_id, source=source, force_update=force_update)
        record_imported_file(db, filepath, account_id, count)
        self._save_learned_mapping(db, filepath, account_id)
        label = self._account_label(db, account_id)
        return (filepath, count, label)

    def _process_pdf(self, db, filepath: str, force_update: bool = False,
                     emit_signal: bool = True) -> tuple | None:
        """Write PDF rows to bronze. Returns (filepath, bronze_count, label) or None."""
        from app.analysis.pdf_parser import parse_pdf_summary, parse_pdf_transactions
        name = Path(filepath).name
        try:
            summary = parse_pdf_summary(filepath)
            rows = parse_pdf_transactions(filepath)
        except Exception as exc:
            record_imported_file(db, filepath, None, 0, "error")
            self.status_message.emit(f"Could not parse {name}: {exc}")
            return None

        # Option B: if last4 uniquely identifies an account, apply CC data silently.
        cc_auto_applied = False
        if summary and summary.has_data() and summary.last_four:
            matched_id = self._find_account_by_last4(db, summary.last_four)
            if matched_id is not None:
                self._apply_cc_balance(db, matched_id, summary)
                label = self._account_label(db, matched_id)
                self.balance_auto_applied.emit(label, summary.new_balance or 0.0)
                cc_auto_applied = True

        if rows:
            account_id = self._guess_account(db, filepath)
            if account_id is None:
                if not force_update:
                    record_imported_file(db, filepath, None, 0, "pending")
                    if emit_signal:
                        self.needs_assignment.emit(filepath)
                return None
            count = self._import_rows(db, rows, account_id, source="pdf", force_update=force_update)
            record_imported_file(db, filepath, account_id, count)
            self._save_learned_mapping(db, filepath, account_id)
            if not cc_auto_applied and summary and summary.has_data() and emit_signal:
                self.credit_card_summary.emit(filepath, summary)
            label = self._account_label(db, account_id)
            return (filepath, count, label)
        else:
            # Summary-only PDF — no transaction rows to import.
            if not cc_auto_applied and summary and summary.has_data() and emit_signal:
                self.credit_card_summary.emit(filepath, summary)
            record_imported_file(db, filepath, None, 0, "imported")
            return None

    def _find_account_by_last4(self, db, last4: str) -> int | None:
        """Return the account id if last4 uniquely matches exactly one account."""
        df = get_active_accounts(db)
        if df.empty:
            return None
        name_mask = df["name"].str.contains(last4, na=False)
        official_mask = df.get("official_name", df["name"]).str.contains(last4, na=False)
        by_last4 = df[name_mask | official_mask]
        if len(by_last4) == 1:
            return int(by_last4.iloc[0]["id"])
        return None

    def _apply_cc_balance(self, db, account_id: int, summary) -> None:
        """Write balance, APR, min payment, and promos from a CC summary to the DB."""
        from datetime import date
        from app.database.queries import update_account_debt_info, save_account_promos

        if summary.new_balance is not None:
            balance = abs(summary.new_balance)
            if 0 < balance < 1_000_000:
                db.execute(
                    "UPDATE silver.accounts SET current_balance = ?, "
                    "type = CASE WHEN type = 'manual' THEN 'credit' ELSE type END, "
                    "balance_as_of = ?, last_updated = now() WHERE id = ?",
                    [balance, date.today().isoformat(), account_id],
                )

        apr_decimal = None
        if summary.apr is not None and 0 < summary.apr <= 50:
            apr_decimal = round(summary.apr / 100.0, 6)

        min_pay = None
        if summary.min_payment is not None and 0 <= summary.min_payment < 100_000:
            min_pay = round(summary.min_payment, 2)

        if apr_decimal is not None or min_pay is not None:
            existing = db.fetchone(
                "SELECT interest_rate, min_payment FROM silver.accounts WHERE id = ?",
                [account_id],
            )
            final_apr = apr_decimal if apr_decimal is not None else (existing[0] if existing else None)
            final_mp  = min_pay    if min_pay    is not None else (existing[1] if existing else None)
            update_account_debt_info(db, account_id, final_apr or 0.0, final_mp or 0.0)

        if summary.promos:
            save_account_promos(db, account_id, summary.promos)

    def _import_rows(self, db, rows: list[dict], account_id: int,
                     source: str = "import", force_update: bool = False) -> int:
        """Write rows to bronze.raw_transactions. Returns count of new rows written."""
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
            is_new = raw_id not in existing
            if not force_update and not is_new:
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
            conflict_sql = (
                "DO UPDATE SET raw_json = excluded.raw_json, ingested_at = now()"
                if force_update else "DO NOTHING"
            )
            db.execute(
                f"INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref) "
                f"VALUES (?, ?, ?, ?) ON CONFLICT (source, source_id) {conflict_sql}",
                [source, raw_id, raw_json, str(account_id)],
            )
            if is_new:
                count += 1
        return count

    # ── Account detection ─────────────────────────────────────────────────────

    def _guess_account(self, db, filepath: str) -> int | None:
        df = get_active_accounts(db)
        if df.empty:
            return None

        # ── 1. Learned mapping from previous assignment ───────────────────────
        key = filename_key(filepath) or content_key(filepath)
        mapped_id = get_file_account_mapping(db, key)
        if mapped_id is not None and (df["id"] == mapped_id).any():
            return mapped_id

        # ── 2. Content fingerprint: last 4 digits of account number ──────────
        last4 = self._extract_last4(filepath)
        if last4:
            name_mask = df["name"].str.contains(last4, na=False)
            official_mask = df.get("official_name", df["name"]).str.contains(last4, na=False)
            by_last4 = df[name_mask | official_mask]
            if len(by_last4) == 1:
                return int(by_last4.iloc[0]["id"])

        # ── 3. Institution name + filename keyword heuristics ─────────────────
        bank = detect_bank(filepath)
        stem = Path(filepath).stem.lower().replace("-", " ").replace("_", " ")

        if bank:
            mask = df["institution_name"].str.lower().str.contains(
                bank.split()[0], na=False
            )
            candidates = df[mask]
        else:
            candidates = df

        if candidates.empty:
            return None

        if "checking" in stem:
            sub = candidates[candidates["subtype"].str.lower().str.contains("checking", na=False)]
            if not sub.empty:
                candidates = sub
        elif "savings" in stem:
            sub = candidates[candidates["subtype"].str.lower().str.contains("savings", na=False)]
            if not sub.empty:
                candidates = sub
        elif any(k in stem for k in ("credit", "card", "visa", "mastercard")):
            sub = candidates[candidates["type"].str.lower() == "credit"]
            if not sub.empty:
                candidates = sub

        if len(candidates) == 1:
            return int(candidates.iloc[0]["id"])
        return None

    def _extract_last4(self, filepath: str) -> str | None:
        ext = Path(filepath).suffix.lower()
        if ext in (".ofx", ".qfx"):
            acct_id = extract_ofx_account_id(filepath)
            if acct_id and len(acct_id) >= 4:
                return acct_id[-4:]
        elif ext == ".pdf":
            try:
                from app.analysis.pdf_parser import parse_pdf_summary
                summary = parse_pdf_summary(filepath)
                if summary and summary.last_four:
                    return summary.last_four
            except Exception:
                pass
        return None

    def _save_learned_mapping(self, db, filepath: str, account_id: int) -> None:
        key = filename_key(filepath) or content_key(filepath)
        save_file_account_mapping(db, key, account_id)

    def _account_label(self, db, account_id: int) -> str:
        row = db.fetchone(
            "SELECT a.name, p.institution_name FROM silver.accounts a "
            "JOIN plaid_items p ON a.plaid_item_id = p.id WHERE a.id = ?",
            [account_id],
        )
        if row:
            return f"{row[1]} {row[0]}"
        return "Unknown Account"

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _wrap(conn):
        """Wrap a raw DuckDB connection in a lightweight Database-like object."""
        from app.database.connection import Database
        db = Database.__new__(Database)
        db.conn = conn
        return db
