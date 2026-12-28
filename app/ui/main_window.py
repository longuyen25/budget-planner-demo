import shutil
from datetime import date

from PyQt6.QtWidgets import (
    QMainWindow, QTabWidget, QFileDialog, QMessageBox, QLabel, QProgressBar,
    QToolBar,
)
from PyQt6.QtCore import QTimer, QEventLoop, Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import QApplication

from app.database.connection import Database
from app.analysis.auto_importer import AutoImporter
from app.ui.dashboard_tab import DashboardTab
from app.ui.accounts_tab import AccountsTab
from app.ui.transactions_tab import TransactionsTab
from app.ui.cash_flow_tab import CashFlowTab
from app.ui.expenses_tab import ExpensesTab
from app.ui.bill_calendar_tab import BillCalendarTab
from app.ui.widgets.sync_status_bar import SyncStatusBar
from app import config


class MainWindow(QMainWindow):
    def __init__(self, db: Database, demo_mode: bool = False):
        super().__init__()
        self.db = db
        self.demo_mode = demo_mode

        self._auto_importer: AutoImporter | None = None
        self._import_queue: list[dict] = []   # dicts: {type, filepath, summary?}
        self._queue_busy = False
        if not demo_mode:
            self._startup_maintenance()
            self._start_auto_importer()
            QTimer.singleShot(3000, self._check_balance_staleness)

        title = "Budget Planner"
        if demo_mode:
            title += " — DEMO MODE"
        self.setWindowTitle(title)
        self.setMinimumSize(1100, 750)

        self._build_menu()
        self._build_toolbar()
        self._build_tabs()

        # Left status: persistent activity label + indeterminate spinner
        self._activity_label = QLabel("")
        self._activity_spinner = QProgressBar()
        self._activity_spinner.setRange(0, 0)
        self._activity_spinner.setFixedWidth(80)
        self._activity_spinner.setFixedHeight(12)
        self._activity_spinner.setVisible(False)
        self.statusBar().addWidget(self._activity_label)
        self.statusBar().addWidget(self._activity_spinner)

        # Right status: sync/ready indicator
        self._status_bar = SyncStatusBar()
        self.statusBar().addPermanentWidget(self._status_bar)

        if demo_mode:
            self.statusBar().showMessage("Demo Mode — no real financial data", 0)

    def _build_menu(self):
        menubar = self.menuBar()

        file_menu = menubar.addMenu("File")

        act_rebuild = QAction("↻ Rebuild Reports", self)
        act_rebuild.setShortcut("Ctrl+Shift+R")
        act_rebuild.triggered.connect(self._rebuild_reports)

        act_rescan = QAction("Rescan Statements Folder", self)
        act_rescan.setShortcut("Ctrl+R")
        act_rescan.triggered.connect(self._rescan_statements)
        act_rescan.setEnabled(not self.demo_mode)

        act_dedup = QAction("Remove Duplicate Transactions…", self)
        act_dedup.triggered.connect(self._remove_duplicates)

        act_export = QAction("Export CSV…", self)
        act_export.triggered.connect(self._export_csv)

        act_backup = QAction("Backup Database…", self)
        act_backup.triggered.connect(self._backup_db)
        act_backup.setEnabled(not self.demo_mode)

        act_quit = QAction("Quit", self)
        act_quit.setShortcut("Ctrl+Q")
        act_quit.triggered.connect(self.close)

        file_menu.addAction(act_rebuild)
        file_menu.addSeparator()
        file_menu.addAction(act_rescan)
        file_menu.addAction(act_dedup)
        file_menu.addAction(act_export)
        file_menu.addSeparator()
        file_menu.addAction(act_backup)
        file_menu.addSeparator()
        file_menu.addAction(act_quit)

        help_menu = menubar.addMenu("Help")
        act_about = QAction("About", self)
        act_about.triggered.connect(self._about)
        help_menu.addAction(act_about)

    def _build_toolbar(self):
        from PyQt6.QtWidgets import QPushButton
        tb = QToolBar("Main Toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setStyleSheet(
            "QToolBar { background: rgba(255, 255, 255, 110); border: none; spacing: 6px; padding: 4px; }"
        )
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        btn = QPushButton("↻  Rebuild Reports")
        btn.setToolTip("Re-run full pipeline (bronze → silver → gold) and refresh all tabs  [Ctrl+Shift+R]")
        btn.setStyleSheet(
            "QPushButton {"
            "  background: rgba(0, 122, 255, 26);"
            "  border: 1px solid rgba(0, 122, 255, 90);"
            "  border-radius: 12px;"
            "  padding: 4px 14px;"
            "  font-size: 13px;"
            "  color: #007AFF;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover { background: rgba(0, 122, 255, 55); }"
            "QPushButton:pressed { background: rgba(0, 122, 255, 90); color: white; }"
        )
        btn.clicked.connect(self._rebuild_reports)
        tb.addWidget(btn)
        self._rebuild_btn = btn

        act_refresh = QAction("↻  Rebuild Reports", self)
        act_refresh.setShortcut("Ctrl+Shift+R")
        act_refresh.triggered.connect(self._rebuild_reports)
        self.addAction(act_refresh)
        self._act_refresh = act_refresh

    def _rebuild_reports(self):
        from app.pipeline.transform import TransformPipeline
        self._act_refresh.setEnabled(False)
        self._rebuild_btn.setEnabled(False)
        self._rebuild_btn.setText("↻  Rebuilding…")
        self._set_activity("Syncing linked banks…")
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        try:
            self._sync_banks()
            self._set_activity("Rebuilding reports…")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            TransformPipeline().run(self.db)
            self._backfill_categories()
        except Exception as e:
            QMessageBox.warning(self, "Rebuild Failed", str(e))
        finally:
            self._set_activity(None)
            self._act_refresh.setEnabled(True)
            self._rebuild_btn.setEnabled(True)
            self._rebuild_btn.setText("↻  Rebuild Reports")
        self._refresh_all()

    def _sync_banks(self):
        """Pull fresh transactions from every linked-account provider that's set up.

        Soft-fails per provider: no linked banks, a missing CLI, or a missing
        SIMPLEFIN_ACCESS_URL shouldn't block a reports rebuild for anyone who
        hasn't (or can't) set one of these up.
        """
        all_failed: dict[str, str] = {}

        from app.analysis import plaid_sync
        try:
            results = plaid_sync.sync_all(self.db)
            all_failed.update({f"Plaid: {k}": v for k, v in results.items() if isinstance(v, str)})
        except FileNotFoundError:
            pass
        except Exception as e:
            all_failed["Plaid"] = str(e)

        from app.analysis import simplefin_sync
        try:
            results = simplefin_sync.sync_all(self.db)
            all_failed.update({f"SimpleFIN: {k}": v for k, v in results.items() if isinstance(v, str)})
        except RuntimeError:
            pass  # not configured yet (no access URL / empty account map)
        except Exception as e:
            all_failed["SimpleFIN"] = str(e)

        if all_failed:
            QMessageBox.warning(
                self, "Bank Sync Issues",
                "Some linked banks didn't sync:\n" +
                "\n".join(f"  {k}: {v}" for k, v in all_failed.items()),
            )

    def _backfill_categories(self):
        from app.analysis.categorizer import guess_category
        df = self.db.df(
            "SELECT id, name FROM silver.transactions "
            "WHERE category_primary IS NULL AND user_category IS NULL"
        )
        for row in df.itertuples():
            cat = guess_category(str(row.name or ""))
            if cat:
                self.db.execute(
                    "UPDATE silver.transactions SET category_primary = ? WHERE id = ?",
                    [cat, int(row.id)],
                )

    def _build_tabs(self):
        tabs = QTabWidget()
        self._dashboard = DashboardTab(self.db)
        self._accounts = AccountsTab(self.db)
        self._transactions = TransactionsTab(self.db)
        self._expenses = ExpensesTab(self.db)
        self._cash_flow = CashFlowTab(self.db)
        self._bills = BillCalendarTab(self.db)

        self._accounts.resync_account_requested.connect(self._resync_account)
        self._transactions.data_changed.connect(self._refresh_all)

        tabs.addTab(self._dashboard, "Dashboard")
        tabs.addTab(self._cash_flow, "Cash Flow")
        tabs.addTab(self._bills, "Bills")
        tabs.addTab(self._expenses, "Expenses")
        tabs.addTab(self._transactions, "Transactions")
        tabs.addTab(self._accounts, "Accounts")
        tabs.currentChanged.connect(self._on_tab_changed)
        self.setCentralWidget(tabs)
        self._tabs = tabs

    def _on_tab_changed(self, index: int):
        tab = self._tabs.widget(index)
        if hasattr(tab, "refresh_accounts"):
            tab.refresh_accounts()
        if hasattr(tab, "refresh"):
            tab.refresh()

    def _rescan_statements(self) -> None:
        if self._auto_importer and self._auto_importer.isRunning():
            self._auto_importer.request_rescan()
            self._status_bar.set_syncing("Rescanning statements folder…")

    def _resync_account(self, account_id: int) -> None:
        if self._auto_importer and self._auto_importer.isRunning():
            self._auto_importer.request_account_resync(account_id)
            self._status_bar.set_syncing("Re-processing files for selected account…")

    def _on_rescan_complete(self, account_id: int) -> None:
        self._refresh_all()
        if account_id:
            for i in range(self._tabs.count()):
                tab = self._tabs.widget(i)
                if hasattr(tab, "_account_combo"):
                    self._tabs.setCurrentIndex(i)
                    combo = tab._account_combo
                    for j in range(combo.count()):
                        if combo.itemData(j) == account_id:
                            combo.setCurrentIndex(j)
                            break
                    break
        self._status_bar.set_ready("Reprocess complete")

    def _refresh_all(self):
        for i in range(self._tabs.count()):
            tab = self._tabs.widget(i)
            if hasattr(tab, "refresh"):
                tab.refresh()

    def _remove_duplicates(self):
        from app.database.queries import count_duplicate_transactions, remove_duplicate_transactions
        from app.pipeline.transform import TransformPipeline
        count = count_duplicate_transactions(self.db)
        if count == 0:
            QMessageBox.information(self, "No Duplicates Found",
                "No duplicate transactions were found.")
            return
        reply = QMessageBox.question(
            self, "Remove Duplicate Transactions",
            f"Found {count} duplicate transaction{'s' if count != 1 else ''} "
            f"(same account, date, amount, and merchant).\n\n"
            f"Remove {'them' if count != 1 else 'it'}? The earliest copy of each group is kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._set_activity("Removing duplicates…")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            removed = remove_duplicate_transactions(self.db)
            self._set_activity("Rebuilding reports…")
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            TransformPipeline().silver_to_gold(self.db)
            self._set_activity(None)
            self._refresh_all()
            QMessageBox.information(self, "Done",
                f"Removed {removed} duplicate transaction{'s' if removed != 1 else ''}.")

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Transactions", "transactions.csv", "CSV (*.csv)")
        if path:
            from app.database.queries import get_transactions
            df = get_transactions(self.db, date(2000, 1, 1), date.today())
            df.to_csv(path, index=False)
            QMessageBox.information(self, "Export Complete", f"Exported {len(df)} transactions to:\n{path}")

    def _backup_db(self):
        path, _ = QFileDialog.getSaveFileName(self, "Backup Database", "budget_backup.duckdb", "DuckDB (*.duckdb)")
        if path:
            shutil.copy2(self.db.path, path)
            QMessageBox.information(self, "Backup Complete", f"Database backed up to:\n{path}")

    def _set_activity(self, msg: str | None) -> None:
        """Update the left-side activity label. Pass None to clear."""
        if msg:
            self._activity_label.setText(f"  {msg}")
            self._activity_spinner.setVisible(True)
            self._status_bar.set_syncing(msg)
        else:
            self._activity_label.setText("")
            self._activity_spinner.setVisible(False)
            self._status_bar.set_ready()

    def _progress_cb(self, msg: str | None) -> None:
        """Progress callback for blocking main-thread pipeline calls."""
        self._set_activity(msg)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def _on_auto_status(self, msg: str) -> None:
        self._set_activity(msg)
        self.statusBar().showMessage(msg, 5000)

    def _startup_maintenance(self) -> None:
        """Remove any leftover duplicates, rebuild gold, and prime insights on every startup."""
        try:
            from app.database.queries import remove_duplicate_transactions
            from app.pipeline.transform import TransformPipeline
            remove_duplicate_transactions(self.db)
            TransformPipeline().silver_to_gold(self.db)
        except Exception:
            pass

    def _start_auto_importer(self) -> None:
        self._auto_importer = AutoImporter(self.db.path, config.STATEMENTS_DIR, self)
        self._auto_importer.new_transactions.connect(self._on_auto_imported)
        self._auto_importer.needs_assignment.connect(self._on_needs_assignment)
        self._auto_importer.credit_card_summary.connect(self._on_credit_card_summary)
        self._auto_importer.balance_auto_applied.connect(self._on_balance_auto_applied)
        self._auto_importer.status_message.connect(self._on_auto_status)
        self._auto_importer.finished.connect(self._refresh_all)
        self._auto_importer.finished.connect(lambda: self._set_activity(None))
        self._auto_importer.rescan_complete.connect(self._on_rescan_complete)
        self._auto_importer.start()

    def _on_auto_imported(self, count: int, label: str) -> None:
        self.statusBar().showMessage(
            f"Auto-imported {count} new transaction{'s' if count != 1 else ''} from {label}", 6000
        )
        self._refresh_all()

    def _on_balance_auto_applied(self, account_label: str, balance: float) -> None:
        self.statusBar().showMessage(
            f"Balance updated: {account_label} → ${balance:,.2f}", 8000
        )
        self._refresh_all()

    def _check_balance_staleness(self) -> None:
        """Warn on startup if any credit account has a missing or stale balance."""
        try:
            df = self.db.df(
                "SELECT name, balance_as_of FROM silver.accounts "
                "WHERE type = 'credit' AND is_active = TRUE"
            )
        except Exception:
            return
        if df.empty:
            return
        stale = []
        today = date.today()
        for _, row in df.iterrows():
            bal_date = row["balance_as_of"]
            if bal_date is None or str(bal_date) in ("NaT", "None", ""):
                stale.append(f"{row['name']} (no statement imported)")
            else:
                try:
                    d = bal_date.date() if hasattr(bal_date, "date") else date.fromisoformat(str(bal_date)[:10])
                    days = (today - d).days
                    if days > 60:
                        stale.append(f"{row['name']} (last updated {days} days ago)")
                except Exception:
                    pass
        if stale:
            self.statusBar().showMessage(
                "Stale balances: " + ", ".join(stale), 12000
            )

    def _on_needs_assignment(self, filepath: str) -> None:
        self._import_queue.append({"type": "assign", "filepath": filepath})
        self._process_import_queue()

    def _on_credit_card_summary(self, filepath: str, summary) -> None:
        self._import_queue.append({"type": "cc", "filepath": filepath, "summary": summary})
        self._process_import_queue()

    def _process_import_queue(self) -> None:
        if self._queue_busy or not self._import_queue:
            return
        self._queue_busy = True
        item = self._import_queue[0]
        total = len(self._import_queue)
        position = 1

        if item["type"] == "assign":
            self._show_assignment_dialog(item["filepath"], position, total)
        else:
            self._show_cc_dialog(item["filepath"], item["summary"], position, total)

    def _queue_done(self) -> None:
        if self._import_queue:
            self._import_queue.pop(0)
        self._queue_busy = False
        self._refresh_all()
        self._process_import_queue()

    def _show_assignment_dialog(self, filepath: str, position: int, total: int) -> None:
        from pathlib import Path
        from app.ui.import_dialog import ImportDialog
        from app.database.queries import record_imported_file
        from app.analysis.importer import parse_file

        name = Path(filepath).name
        counter = f" ({position} of {total})" if total > 1 else ""

        dlg = ImportDialog(self.db, self)
        dlg.setWindowTitle(f"Import Statement{counter}")
        dlg._filepath = filepath  # keeps source consistent with auto-importer ("csv" not "import")
        dlg._file_label.setText(name)
        dlg._file_label.setStyleSheet("")
        try:
            dlg._parsed_rows = parse_file(filepath)
            dlg._populate_preview()
        except Exception:
            pass

        if Path(filepath).suffix.lower() == ".pdf":
            try:
                from app.analysis.pdf_parser import parse_pdf_summary
                dlg._pdf_summary = parse_pdf_summary(filepath)
                if dlg._pdf_summary and dlg._pdf_summary.has_data():
                    dlg._show_cc_summary(dlg._pdf_summary)
            except Exception:
                pass

        try:
            if dlg._parsed_rows:
                existing = dlg._fetch_existing_ids([r["raw_id"] for r in dlg._parsed_rows])
                new_count = sum(1 for r in dlg._parsed_rows if r["raw_id"] not in existing)
                if new_count == 0:
                    record_imported_file(self.db, filepath, None, 0, "imported")
                    QTimer.singleShot(0, self._queue_done)
                    return
        except Exception:
            pass

        if total > 1:
            skip_note = QLabel(f"<i>{total - position} more file(s) will follow after this one.</i>")
            dlg.layout().insertWidget(1, skip_note)

        try:
            result = dlg.exec()
            if result == dlg.DialogCode.Accepted:
                confirmed_id = dlg._acct_combo.currentData()
                record_imported_file(self.db, filepath, confirmed_id, 0, "imported")
                if confirmed_id is not None:
                    from app.analysis.auto_importer import filename_key, content_key
                    from app.database.queries import save_file_account_mapping
                    key = filename_key(filepath) or content_key(filepath)
                    save_file_account_mapping(self.db, key, confirmed_id)
            else:
                record_imported_file(self.db, filepath, None, 0, "skipped")
        except Exception:
            record_imported_file(self.db, filepath, None, 0, "skipped")
        finally:
            QTimer.singleShot(0, self._queue_done)

    def _show_cc_dialog(self, filepath: str, summary, position: int, total: int) -> None:
        from pathlib import Path
        from app.ui.import_dialog import ImportDialog

        name = Path(filepath).name
        counter = f" ({position} of {total})" if total > 1 else ""
        bal = f"${summary.new_balance:,.2f}" if summary.new_balance else "—"
        apr = f"{summary.apr:.2f}%" if summary.apr else "—"
        mp  = f"${summary.min_payment:,.2f}" if summary.min_payment else "—"

        reply = QMessageBox.question(
            self, f"Credit Card Statement{counter}",
            f"{name}\n\nBalance: {bal}   APR: {apr}   Min Payment: {mp}\n\n"
            "Open to apply these values to an account?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            dlg = ImportDialog(self.db, self)
            dlg.setWindowTitle(f"Import Statement{counter}")
            dlg._pdf_summary = summary
            dlg._show_cc_summary(summary)
            dlg.exec()
        QTimer.singleShot(0, self._queue_done)

    def closeEvent(self, event):
        if self._auto_importer and self._auto_importer.isRunning():
            self._auto_importer.stop()
            self._auto_importer.wait(8000)
        self.db.close()
        super().closeEvent(event)

    def _about(self):
        QMessageBox.about(self, "About Budget Planner",
            f"Budget Planner v{config.APP_VERSION}\n\n"
            "A local, private household budget app.\n"
            "All your data stays on this machine.")
