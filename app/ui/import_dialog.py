import json
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFileDialog, QComboBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QMessageBox, QInputDialog, QGroupBox, QFormLayout,
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from app.analysis.categorizer import normalize
from app.database.connection import Database
from app.database.queries import (
    get_active_accounts, upsert_account,
    update_account_debt_info, save_account_promos,
)
from app.database.schema import Account
from app.analysis.importer import parse_file
from app.pipeline.transform import TransformPipeline


class ImportDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Import Bank Statements")
        self.setMinimumSize(760, 560)
        self._parsed_rows: list[dict] = []
        self._pdf_summary = None
        self._filepath: Optional[str] = None
        self._build_ui()
        self._load_accounts()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # File row
        file_row = QHBoxLayout()
        self._file_label = QLabel("No file selected")
        self._file_label.setStyleSheet("color: gray;")
        btn_browse = QPushButton("Browse…")
        btn_browse.setFixedWidth(90)
        btn_browse.clicked.connect(self._browse)
        file_row.addWidget(QLabel("File:"))
        file_row.addWidget(self._file_label, 1)
        file_row.addWidget(btn_browse)
        layout.addLayout(file_row)

        # Account row
        acct_row = QHBoxLayout()
        self._acct_combo = QComboBox()
        self._acct_combo.setMinimumWidth(320)
        acct_row.addWidget(QLabel("Account:"))
        acct_row.addWidget(self._acct_combo)
        acct_row.addStretch()
        layout.addLayout(acct_row)

        # Credit card summary panel (shown only for PDFs with detected data)
        self._cc_group = QGroupBox("Credit Card Info Detected")
        self._cc_group.setVisible(False)
        cc_form = QFormLayout(self._cc_group)
        self._cc_balance  = QLabel("—")
        self._cc_apr      = QLabel("—")
        self._cc_min_pay  = QLabel("—")
        self._cc_last4    = QLabel("—")
        self._cc_promos   = QLabel("")
        self._cc_promos.setWordWrap(True)
        self._btn_update_cc = QPushButton("Update Account with These Values")
        self._btn_update_cc.clicked.connect(self._update_cc_info)
        cc_form.addRow("Account ending:", self._cc_last4)
        cc_form.addRow("Balance:", self._cc_balance)
        cc_form.addRow("Purchase APR:", self._cc_apr)
        cc_form.addRow("Minimum Payment:", self._cc_min_pay)
        cc_form.addRow("Promo Balances:", self._cc_promos)
        cc_form.addRow(self._btn_update_cc)
        layout.addWidget(self._cc_group)

        # Summary
        self._summary_label = QLabel("")
        self._summary_label.setStyleSheet("font-style: italic; color: #555;")
        layout.addWidget(self._summary_label)

        # Preview table
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Date", "Description", "Amount", "Status"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.setColumnWidth(0, 100)
        self._table.setColumnWidth(2, 110)
        self._table.setColumnWidth(3, 85)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self._table)

        # Buttons
        btn_row = QHBoxLayout()
        self._btn_import = QPushButton("Import New Transactions")
        self._btn_import.setEnabled(False)
        btn_cancel = QPushButton("Cancel")
        self._btn_import.clicked.connect(self._do_import)
        btn_cancel.clicked.connect(self.reject)
        btn_row.addStretch()
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(self._btn_import)
        layout.addLayout(btn_row)

    def _load_accounts(self):
        self._acct_combo.blockSignals(True)
        current_id = self._acct_combo.currentData()
        self._acct_combo.clear()
        df = get_active_accounts(self.db)
        restore_idx = 0
        for i, (_, row) in enumerate(df.iterrows()):
            label = f"{row['institution_name']} — {row['name']}"
            self._acct_combo.addItem(label, userData=int(row["id"]))
            if int(row["id"]) == current_id:
                restore_idx = i
        self._acct_combo.addItem("＋ New manual account…", userData=None)
        self._acct_combo.setCurrentIndex(restore_idx)
        self._acct_combo.blockSignals(False)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Statement File", "",
            "Bank Statements (*.ofx *.qfx *.csv *.pdf);;All Files (*)",
        )
        if not path:
            return
        self._filepath = path
        self._file_label.setText(Path(path).name)
        self._file_label.setStyleSheet("")
        self._cc_group.setVisible(False)
        self._pdf_summary = None
        try:
            # PDFs: also try to extract credit card summary
            if Path(path).suffix.lower() == ".pdf":
                from app.analysis.pdf_parser import parse_pdf_summary
                self._pdf_summary = parse_pdf_summary(path)
                if self._pdf_summary and self._pdf_summary.has_data():
                    self._show_cc_summary(self._pdf_summary)
            self._parsed_rows = parse_file(path)
            self._populate_preview()
        except Exception as exc:
            QMessageBox.warning(self, "Parse Error", str(exc))
            self._parsed_rows = []
            self._table.setRowCount(0)
            self._summary_label.setText("")
            self._btn_import.setEnabled(False)

    def _populate_preview(self):
        rows = self._parsed_rows
        existing = self._fetch_existing_ids([r["raw_id"] for r in rows])
        new_count = sum(1 for r in rows if r["raw_id"] not in existing)
        dup_count = len(rows) - new_count
        self._summary_label.setText(
            f"{len(rows)} transactions found — {new_count} new, {dup_count} already imported"
        )
        self._btn_import.setEnabled(new_count > 0)

        self._table.setRowCount(0)
        for row in sorted(rows, key=lambda r: r["date"], reverse=True):
            is_dup = row["raw_id"] in existing
            sign = "+" if row["is_income"] else "−"
            amt_str = f"{sign}${row['amount']:,.2f}"
            status = "duplicate" if is_dup else "new"
            bg = QColor(210, 210, 210) if is_dup else QColor(210, 240, 210)

            r_idx = self._table.rowCount()
            self._table.insertRow(r_idx)
            for col, val in enumerate([str(row["date"]), row["name"], amt_str, status]):
                item = QTableWidgetItem(val)
                item.setBackground(bg)
                if col == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self._table.setItem(r_idx, col, item)

    def _fetch_existing_ids(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        placeholders = ",".join("?" * len(ids))
        df = self.db.df(
            f"SELECT plaid_transaction_id FROM silver.transactions "
            f"WHERE plaid_transaction_id IN ({placeholders})",
            ids,
        )
        return set(df["plaid_transaction_id"].tolist())

    def _do_import(self):
        try:
            acct_id = self._acct_combo.currentData()
            if acct_id is None:
                acct_id = self._create_manual_account()
                if acct_id is None:
                    return
                self._load_accounts()

            source = (
                Path(self._filepath).suffix.lower().lstrip(".")
                if self._filepath else "import"
            )
            existing = self._fetch_existing_ids([r["raw_id"] for r in self._parsed_rows])
            imported = 0
            for row in self._parsed_rows:
                raw_id = row["raw_id"]
                if raw_id in existing:
                    continue
                from app.analysis.categorizer import guess_category
                raw_json = json.dumps({
                    "plaid_transaction_id": raw_id,
                    "date": str(row["date"]),
                    "amount": float(row["amount"]),
                    "name": str(row["name"]),
                    "is_income": bool(row.get("is_income", False)),
                    "is_transfer": bool(row.get("is_transfer", False)),
                    "category_primary": normalize(row["category"]) if row.get("category") else guess_category(str(row.get("name", ""))),
                })
                self.db.execute(
                    "INSERT INTO bronze.raw_transactions (source, source_id, raw_json, account_ref) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT (source, source_id) DO NOTHING",
                    [source, raw_id, raw_json, str(acct_id)],
                )
                imported += 1

            if imported:
                progress_cb = getattr(self.parent(), '_progress_cb', None)
                TransformPipeline().run(self.db, progress_cb=progress_cb)

            if self._pdf_summary and self._pdf_summary.has_data():
                self._apply_cc_summary(acct_id)

            QMessageBox.information(
                self, "Import Complete",
                f"Imported {imported} new transaction{'s' if imported != 1 else ''}.",
            )
            self.accept()
        except Exception as exc:
            import traceback
            QMessageBox.critical(
                self, "Import Error",
                f"Import failed:\n\n{exc}\n\n{traceback.format_exc()}"
            )

    def _show_cc_summary(self, summary) -> None:
        self._cc_last4.setText(f"···· {summary.last_four}" if summary.last_four else "Unknown")
        self._cc_balance.setText(f"${summary.new_balance:,.2f}" if summary.new_balance else "—")
        self._cc_apr.setText(f"{summary.apr:.2f}%" if summary.apr else "—")
        self._cc_min_pay.setText(f"${summary.min_payment:,.2f}" if summary.min_payment else "—")
        if summary.promos:
            lines = []
            for p in summary.promos:
                end = p.promo_end_date.strftime("%-m/%-d/%y") if p.promo_end_date else "no deadline"
                tag = "⚠ deferred" if p.is_deferred_interest else "0% installment"
                lines.append(f"${p.promo_balance:,.2f} at 0% APR ({tag}) — expires {end}")
            self._cc_promos.setText("\n".join(lines))
            self._cc_promos.setStyleSheet("color: #c0392b; font-size: 11px;")
        else:
            self._cc_promos.setText("None detected")
            self._cc_promos.setStyleSheet("color: #888; font-size: 11px;")
        self._cc_group.setVisible(True)
        if summary.last_four:
            self._auto_select_account_by_last4(summary.last_four)

    def _auto_select_account_by_last4(self, last4: str) -> None:
        """Pre-select the account whose name contains the last4 digits of the card."""
        for i in range(self._acct_combo.count()):
            label = self._acct_combo.itemText(i)
            if last4 in label:
                self._acct_combo.setCurrentIndex(i)
                return

    def _current_account_id(self) -> int | None:
        data = self._acct_combo.currentData()
        return int(data) if data is not None else None

    def _apply_cc_summary(self, acct_id: int) -> None:
        s = self._pdf_summary
        if not s:
            return

        if s.new_balance is not None:
            balance = abs(s.new_balance)  # always store as positive owed amount
            if 0 < balance < 1_000_000:   # sanity-check against parser noise
                self.db.execute(
                    "UPDATE silver.accounts SET current_balance = ?, "
                    "type = CASE WHEN type = 'manual' THEN 'credit' ELSE type END, "
                    "balance_as_of = CURRENT_DATE, last_updated = now() WHERE id = ?",
                    [balance, acct_id]
                )

        # Normalise APR: parser returns percent (27.74); DB stores decimal (0.2774).
        # Guard against mis-parsed values outside a realistic CC range (0–50 %).
        apr_decimal: Optional[float] = None
        if s.apr is not None and 0 < s.apr <= 50:
            apr_decimal = round(s.apr / 100.0, 6)

        min_pay: Optional[float] = None
        if s.min_payment is not None and 0 <= s.min_payment < 100_000:
            min_pay = round(s.min_payment, 2)

        if apr_decimal is not None or min_pay is not None:
            existing = self.db.fetchone(
                "SELECT interest_rate, min_payment FROM silver.accounts WHERE id = ?", [acct_id]
            )
            final_apr = apr_decimal if apr_decimal is not None else (existing[0] if existing else None)
            final_mp  = min_pay    if min_pay    is not None else (existing[1] if existing else None)
            update_account_debt_info(self.db, acct_id, final_apr or 0.0, final_mp or 0.0)

        if s.promos:
            save_account_promos(self.db, acct_id, s.promos)

    def _update_cc_info(self) -> None:
        acct_id = self._current_account_id()
        if acct_id is None:
            QMessageBox.warning(self, "Select Account",
                                "Please select an account above before updating.")
            return
        self._apply_cc_summary(acct_id)
        self._btn_update_cc.setText("✓ Updated")
        self._btn_update_cc.setEnabled(False)

    def _create_manual_account(self) -> int | None:
        name, ok = QInputDialog.getText(
            self, "New Account", "Account name (e.g. Chase Checking):"
        )
        if not ok or not name.strip():
            return None
        item_id = self._ensure_manual_item()
        slug = name.strip().lower().replace(" ", "_")
        is_cc = bool(self._pdf_summary and self._pdf_summary.has_data())
        acct = Account(
            plaid_item_id=item_id,
            plaid_account_id=f"manual_{slug}",
            name=name.strip(),
            type="credit" if is_cc else "manual",
        )
        return upsert_account(self.db, acct)

    def _ensure_manual_item(self) -> int:
        row = self.db.fetchone(
            "SELECT id FROM plaid_items WHERE item_id = '__manual__'"
        )
        if row:
            return row[0]
        self.db.execute(
            "INSERT INTO plaid_items "
            "(item_id, institution_id, institution_name, access_token_enc) "
            "VALUES ('__manual__', '__manual__', 'Manual Import', CAST('' AS BLOB))"
        )
        row = self.db.fetchone(
            "SELECT id FROM plaid_items WHERE item_id = '__manual__'"
        )
        return row[0]
