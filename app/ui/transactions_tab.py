from datetime import date
from typing import Optional

import pandas as pd
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableView, QLineEdit,
    QComboBox, QCompleter, QDateEdit, QLabel, QMenu, QDialog, QFormLayout,
    QDialogButtonBox, QCheckBox, QTextEdit, QStyledItemDelegate, QAbstractItemDelegate,
    QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView,
)
from PyQt6.QtCore import Qt, QAbstractTableModel, QModelIndex, QDate, QSortFilterProxyModel, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QStandardItem, QColor, QFont

from app.database.connection import Database
from app.database.queries import (
    get_transactions, get_active_accounts, update_transaction_category,
    update_transaction_flags, propagate_category_by_merchant,
    count_propagatable_by_merchant, get_used_categories,
    delete_transaction, propagate_transfer_by_name,
    count_similar_transactions, delete_similar_transactions,
)
from app.analysis.categorizer import (
    get_all_categories, normalize, grouped_categories, CATEGORY_GROUPS,
)


def _safe_str(v) -> str:
    """None/NaN-safe stringification — a value from a filtered, all-null result
    column can come back as float NaN rather than None, and NaN is truthy in
    Python so `nan_value or fallback` doesn't fall through like an empty/None
    value would."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v)


class TransactionModel(QAbstractTableModel):
    COLUMNS = ["Date", "Account", "Merchant", "Category", "Amount", "Balance", "Pending"]
    SORT_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__()
        self._df = pd.DataFrame()

    def load(self, df: pd.DataFrame):
        self.beginResetModel()
        self._df = df.reset_index(drop=True)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self._df)

    def columnCount(self, parent=QModelIndex()):
        return len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or self._df.empty:
            return None
        row = self._df.iloc[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0: return str(row["date"])
            if col == 1: return row.get("account_name", "")
            if col == 2: return _safe_str(row.get("merchant_name")) or _safe_str(row.get("name"))
            if col == 3:
                if row.get("is_transfer"):
                    return "Transfer"
                cat = row.get("user_category")
                if cat is None or (isinstance(cat, float) and pd.isna(cat)):
                    cat = row.get("category_primary")
                if cat is None or (isinstance(cat, float) and pd.isna(cat)):
                    return "—"
                return normalize(str(cat))
            if col == 4:
                prefix = "+" if row.get("is_income") else "-"
                return f"{prefix}${row['amount']:,.2f}"
            if col == 5:
                if row.get("account_type") == "credit":
                    bal = row.get("running_balance")
                    return f"${bal:,.2f}" if bal is not None else "—"
                return "—"
            if col == 6: return "Yes" if row.get("pending") else ""
        if role == Qt.ItemDataRole.UserRole:
            return int(row["id"]) if "id" in self._df.columns else None
        if role == self.SORT_ROLE:
            if col == 0: return str(row["date"])
            if col == 1: return row.get("account_name", "")
            if col == 2: return (_safe_str(row.get("merchant_name")) or _safe_str(row.get("name"))).lower()
            if col == 3:
                if row.get("is_transfer"):
                    return "transfer"
                cat = _safe_str(row.get("user_category")) or _safe_str(row.get("category_primary"))
                return cat.lower()
            if col == 4:
                prefix = "B" if row.get("is_income") else "A"  # A sorts before B → expenses first by default
                return f"{prefix}{row['amount']:015.2f}"
            if col == 5:
                bal = row.get("running_balance")
                return f"{bal:015.2f}" if bal is not None else ""
            if col == 6: return "1" if row.get("pending") else "0"
        if role == Qt.ItemDataRole.ForegroundRole:
            from PyQt6.QtGui import QColor
            if col == 4:
                return QColor("#2e7d32") if row.get("is_income") else QColor("#c62828")
        return None

    def flags(self, index):
        base = super().flags(index)
        if index.column() == 3 and not self._df.empty:
            return base | Qt.ItemFlag.ItemIsEditable
        return base

    def get_row(self, row_index: int) -> Optional[pd.Series]:
        if row_index < 0 or row_index >= len(self._df):
            return None
        return self._df.iloc[row_index]


class CategoryDelegate(QStyledItemDelegate):
    def __init__(self, db: Database, model: TransactionModel, proxy: QSortFilterProxyModel,
                 refresh_cb, propagate_cb, parent=None):
        super().__init__(parent)
        self._db = db
        self._model = model
        self._proxy = proxy
        self._refresh_cb = refresh_cb
        self._propagate_cb = propagate_cb

    def createEditor(self, parent, option, index):
        source_index = self._proxy.mapToSource(index)
        row = self._model.get_row(source_index.row())
        if row is None or row.get("is_transfer"):
            return None

        combo = QComboBox(parent)
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)

        used = get_used_categories(self._db)
        canonical = [c for c in get_all_categories() if c not in used]
        all_names = list(used)

        for cat in used:
            combo.addItem(cat)
        if used and canonical:
            sep = QStandardItem("─────────────────")
            sep.setFlags(Qt.ItemFlag.NoItemFlags)
            combo.model().appendRow(sep)  # type: ignore[union-attr]
        for label, value, is_header in grouped_categories(canonical):
            combo.addItem(label)
            if is_header:
                item = combo.model().item(combo.count() - 1)
                if item is not None:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                all_names.append(value)

        completer = QCompleter(all_names, combo)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        combo.setCompleter(completer)

        combo.activated.connect(lambda: self.commitData.emit(combo))
        combo.activated.connect(
            lambda: self.closeEditor.emit(combo, QAbstractItemDelegate.EndEditHint.NoHint)
        )

        QTimer.singleShot(0, combo.showPopup)
        return combo

    def setEditorData(self, editor, index):
        source_index = self._proxy.mapToSource(index)
        row = self._model.get_row(source_index.row())
        if row is None:
            return
        cat = row.get("user_category") or row.get("category_primary")
        if isinstance(cat, float) and pd.isna(cat):
            cat = None
        if cat:
            normalized = normalize(str(cat))
            idx = editor.findText(normalized, Qt.MatchFlag.MatchFixedString | Qt.MatchFlag.MatchCaseSensitive)
            if idx >= 0:
                editor.setCurrentIndex(idx)
            else:
                editor.setCurrentText(normalized)

    def setModelData(self, editor, model, index):
        chosen = editor.currentText().strip()
        if not chosen or "─" in chosen:
            return
        source_index = self._proxy.mapToSource(index)
        row = self._model.get_row(source_index.row())
        if row is None:
            return
        txn_id = int(row["id"])
        update_transaction_category(self._db, txn_id, chosen)
        QTimer.singleShot(0, lambda: self._propagate_cb(txn_id, chosen))


class TransactionsTab(QWidget):
    data_changed = pyqtSignal()   # emitted after any write that rebuilds gold

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._model = TransactionModel()
        self._proxy = QSortFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.setSortRole(TransactionModel.SORT_ROLE)
        self._build_ui()
        self.refresh_accounts()
        self.refresh()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # Filter bar
        filter_row = QHBoxLayout()
        self._date_start = QDateEdit(QDate.currentDate().addMonths(-1))
        self._date_start.setCalendarPopup(True)
        self._date_end = QDateEdit(QDate.currentDate())
        self._date_end.setCalendarPopup(True)
        self._account_combo = QComboBox()
        self._account_combo.addItem("All Accounts", None)
        self._category_combo = QComboBox()
        self._category_combo.addItem("All Categories", None)
        for label, value, is_header in grouped_categories(get_all_categories()):
            self._category_combo.addItem(label, value)
            if is_header:
                idx = self._category_combo.count() - 1
                item = self._category_combo.model().item(idx)
                if item is not None:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search…")

        for widget in [
            QLabel("From:"), self._date_start,
            QLabel("To:"), self._date_end,
            self._account_combo, self._category_combo, self._search
        ]:
            filter_row.addWidget(widget)
        layout.addLayout(filter_row)

        sub_tabs = QTabWidget()
        layout.addWidget(sub_tabs)

        summary_tab = QWidget()
        summary_layout = QVBoxLayout(summary_tab)
        summary_layout.setContentsMargins(0, 8, 0, 0)

        self._summary_table = QTableWidget(0, 3)
        self._summary_table.setHorizontalHeaderLabels(["Category", "Txns", "Total"])
        self._summary_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        for i in (1, 2):
            self._summary_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)
        self._summary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._summary_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._summary_table.setAlternatingRowColors(True)
        self._summary_table.verticalHeader().setVisible(False)
        summary_layout.addWidget(self._summary_table)

        sub_tabs.addTab(summary_tab, "Summary")

        list_tab = QWidget()
        list_layout = QVBoxLayout(list_tab)
        list_layout.setContentsMargins(0, 8, 0, 0)

        self._table = QTableView()
        self._table.setModel(self._proxy)
        self._table.setSortingEnabled(True)
        self._table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._context_menu)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.clicked.connect(self._on_cell_clicked)

        self._delegate = CategoryDelegate(self.db, self._model, self._proxy,
                                          self.refresh, self._prompt_propagate, self)
        self._table.setItemDelegateForColumn(3, self._delegate)

        list_layout.addWidget(self._table)

        self._footer = QLabel()
        list_layout.addWidget(self._footer)

        sub_tabs.addTab(list_tab, "List")

        self._date_start.dateChanged.connect(self.refresh)
        self._date_end.dateChanged.connect(self.refresh)
        self._account_combo.currentIndexChanged.connect(self.refresh)
        self._category_combo.currentIndexChanged.connect(self.refresh)
        self._search.textChanged.connect(self.refresh)

    def refresh_accounts(self):
        """Rebuild the account dropdown. Call after accounts change, not on every filter."""
        current_id = self._account_combo.currentData()
        self._account_combo.blockSignals(True)
        self._account_combo.clear()
        self._account_combo.addItem("All Accounts", None)
        accounts_df = get_active_accounts(self.db)
        restore_idx = 0
        for i, (_, row) in enumerate(accounts_df.iterrows(), start=1):
            self._account_combo.addItem(row["name"], int(row["id"]))
            if int(row["id"]) == current_id:
                restore_idx = i
        self._account_combo.setCurrentIndex(restore_idx)
        self._account_combo.blockSignals(False)

    def refresh(self):
        start = self._date_start.date().toPyDate()
        end = self._date_end.date().toPyDate()
        account_id = self._account_combo.currentData()
        category = self._category_combo.currentData()
        search = self._search.text().strip() or None
        df = get_transactions(self.db, start, end, account_id, category, search)
        self._model.load(df)
        total = df["amount"].sum() if not df.empty else 0
        self._footer.setText(f"{len(df)} transactions  |  Total: ${total:,.2f}")
        self._load_summary(df)

    def _load_summary(self, df: pd.DataFrame):
        self._summary_table.setRowCount(0)
        if df.empty:
            return

        is_income = df["is_income"].fillna(False).astype(bool)
        is_transfer = df["is_transfer"].fillna(False).astype(bool)
        pending = df["pending"].fillna(False).astype(bool)
        spend = df[~is_income & ~is_transfer & ~pending].copy()
        if spend.empty:
            return
        spend["category"] = (spend["user_category"].fillna(spend["category_primary"])
                              .fillna("Other"))
        agg = spend.groupby("category")["amount"].agg(["count", "sum"])

        def fmt(v: float) -> str:
            return f"${v:,.2f}" if v else "—"

        def add_row(label, count, amount, indent=False, bold=False, bg=None):
            r = self._summary_table.rowCount()
            self._summary_table.insertRow(r)
            text = f"    {label}" if indent else label
            name_item = QTableWidgetItem(text)
            count_item = QTableWidgetItem("" if count is None else str(int(count)))
            amount_item = QTableWidgetItem(fmt(amount))
            count_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            amount_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for item in (name_item, count_item, amount_item):
                if bold:
                    f = QFont()
                    f.setBold(True)
                    item.setFont(f)
                if bg:
                    item.setBackground(bg)
                    item.setForeground(QColor("#111111"))
            self._summary_table.setItem(r, 0, name_item)
            self._summary_table.setItem(r, 1, count_item)
            self._summary_table.setItem(r, 2, amount_item)

        GROUP_BG = QColor(240, 240, 240)
        group_of = {m: g for g, members in CATEGORY_GROUPS.items() for m in members}

        blocks = []  # (total, kind, payload)
        seen_groups = set()
        for cat in agg.index:
            group = group_of.get(cat)
            if group is None:
                blocks.append((agg.loc[cat, "sum"], "row", cat))
            elif group not in seen_groups:
                seen_groups.add(group)
                members = [m for m in CATEGORY_GROUPS[group] if m in agg.index]
                group_total = agg.loc[members, "sum"].sum()
                group_count = agg.loc[members, "count"].sum()
                children = sorted(members, key=lambda c: -agg.loc[c, "sum"])
                blocks.append((group_total, "group", (group, group_count, children)))
        blocks.sort(key=lambda b: -b[0])

        for _, kind, payload in blocks:
            if kind == "row":
                cat = payload
                add_row(cat, agg.loc[cat, "count"], agg.loc[cat, "sum"])
            else:
                group, group_count, children = payload
                group_total = sum(agg.loc[c, "sum"] for c in children)
                add_row(group, group_count, group_total, bold=True, bg=GROUP_BG)
                for child in children:
                    add_row(child, agg.loc[child, "count"], agg.loc[child, "sum"], indent=True)

        add_row("TOTAL", spend.shape[0], spend["amount"].sum(), bold=True)

    def _context_menu(self, pos):
        proxy_index = self._table.indexAt(pos)
        if not proxy_index.isValid():
            return
        source_index = self._proxy.mapToSource(proxy_index)
        row = self._model.get_row(source_index.row())
        if row is None:
            return
        txn_id = int(row["id"])

        txn_name = row.get("merchant_name") or row.get("name", "")

        menu = QMenu(self)
        act_cat = QAction("Edit Category…", self)
        act_transfer = QAction("Mark as Transfer", self)
        act_transfer_all = QAction(f"Mark all \"{txn_name[:40]}\" as Transfer…", self)
        act_income = QAction("Mark as Income", self)
        act_note = QAction("Add Note…", self)
        act_delete = QAction("Delete Transaction…", self)
        act_delete_similar = QAction(f"Flag similar \"{txn_name[:30]}\" as duplicates…", self)
        current = row.get("user_category") or row.get("category_primary")
        if isinstance(current, float) and pd.isna(current):
            current = None
        act_cat.triggered.connect(lambda: self._edit_category(txn_id, current_cat=str(current) if current else None))
        act_transfer.triggered.connect(lambda: update_transaction_flags(self.db, txn_id, is_transfer=True))
        act_transfer_all.triggered.connect(lambda: self._mark_all_as_transfer(txn_id))
        act_income.triggered.connect(lambda: update_transaction_flags(self.db, txn_id, is_income=True))
        act_note.triggered.connect(lambda: self._add_note(txn_id))
        act_delete.triggered.connect(lambda: self._delete_transaction(txn_id))
        act_delete_similar.triggered.connect(lambda: self._delete_similar(txn_id))
        menu.addActions([act_cat, act_transfer, act_transfer_all, act_income, act_note])
        menu.addSeparator()
        menu.addAction(act_delete)
        menu.addAction(act_delete_similar)
        menu.exec(self._table.viewport().mapToGlobal(pos))
        self.refresh()

    def _on_cell_clicked(self, proxy_index: QModelIndex):
        if proxy_index.column() == 3:
            self._table.edit(proxy_index)

    def _edit_category(self, txn_id: int, current_cat: Optional[str] = None):
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Category")
        dlg.setMinimumWidth(300)
        form = QFormLayout(dlg)

        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)

        used = get_used_categories(self.db)
        canonical = [c for c in get_all_categories() if c not in used]
        all_names: list[str] = []

        for cat in used:
            combo.addItem(cat)
            all_names.append(cat)

        if used and canonical:
            sep = QStandardItem("─────────────────")
            sep.setFlags(Qt.ItemFlag.NoItemFlags)
            combo.model().appendRow(sep)  # type: ignore[union-attr]

        for cat in canonical:
            combo.addItem(cat)
            all_names.append(cat)

        completer = QCompleter(all_names, combo)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        combo.setCompleter(completer)

        if current_cat:
            normalized = normalize(current_cat)
            idx = combo.findText(normalized, Qt.MatchFlag.MatchFixedString | Qt.MatchFlag.MatchCaseSensitive)
            if idx >= 0:
                combo.setCurrentIndex(idx)
            else:
                combo.setCurrentText(normalized)

        form.addRow("Category:", combo)
        hint = QLabel("<small>Type to search · Enter a custom name to create it</small>")
        hint.setWordWrap(True)
        form.addRow(hint)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            chosen = combo.currentText().strip()
            if not chosen:
                return
            update_transaction_category(self.db, txn_id, chosen)
            self._prompt_propagate(txn_id, chosen)

    def _prompt_propagate(self, txn_id: int, chosen: str) -> None:
        from PyQt6.QtWidgets import QMessageBox
        count, merchant = count_propagatable_by_merchant(self.db, txn_id)
        if count:
            label = merchant[:50] if merchant else "this merchant"
            reply = QMessageBox.question(
                self,
                "Apply to Similar Transactions",
                f"Apply \"{chosen}\" to {count} other uncategorised "
                f"\"{label}\" transaction{'s' if count != 1 else ''}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                propagate_category_by_merchant(self.db, txn_id, chosen)
        from app.pipeline.transform import TransformPipeline
        TransformPipeline().silver_to_gold(self.db)
        self.data_changed.emit()
        self.refresh()

    def _mark_all_as_transfer(self, txn_id: int):
        update_transaction_flags(self.db, txn_id, is_transfer=True)
        count, name = propagate_transfer_by_name(self.db, txn_id)
        total = count + 1
        from app.pipeline.transform import TransformPipeline
        TransformPipeline().silver_to_gold(self.db)
        self.data_changed.emit()
        self._footer.setText(
            f"Marked {total} \"{name[:50]}\" transaction{'s' if total != 1 else ''} as transfer"
        )

    def _delete_transaction(self, txn_id: int):
        from PyQt6.QtWidgets import QMessageBox
        reply = QMessageBox.question(
            self, "Delete Transaction",
            "Permanently delete this transaction? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            delete_transaction(self.db, txn_id)
            from app.pipeline.transform import TransformPipeline
            TransformPipeline().silver_to_gold(self.db)
            self.data_changed.emit()
            self.refresh()

    def _delete_similar(self, txn_id: int):
        from PyQt6.QtWidgets import QMessageBox
        count, label = count_similar_transactions(self.db, txn_id)
        if count == 0:
            QMessageBox.information(self, "No Similar Transactions",
                "No other transactions found with the same merchant.")
            return
        reply = QMessageBox.question(
            self, "Flag as Duplicates",
            f"Delete {count} other \"{label[:50]}\" transaction{'s' if count != 1 else ''} "
            f"as duplicate{'s' if count != 1 else ''}?\n\n"
            "This keeps only the selected transaction. This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            removed, _ = delete_similar_transactions(self.db, txn_id)
            from app.pipeline.transform import TransformPipeline
            TransformPipeline().silver_to_gold(self.db)
            self.data_changed.emit()
            self.refresh()
            self._footer.setText(
                f"Deleted {removed} duplicate \"{label[:40]}\" "
                f"transaction{'s' if removed != 1 else ''}"
            )

    def _add_note(self, txn_id: int):
        dlg = QDialog(self)
        dlg.setWindowTitle("Add Note")
        form = QFormLayout(dlg)
        editor = QTextEdit()
        editor.setFixedHeight(80)
        form.addRow("Note:", editor)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            update_transaction_flags(self.db, txn_id, notes=editor.toPlainText())
