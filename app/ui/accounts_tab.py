from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem,
    QPushButton, QMessageBox, QDialog, QFormLayout, QDoubleSpinBox,
    QDialogButtonBox, QLabel,
)
from PyQt6.QtCore import Qt, pyqtSignal

from app.database.connection import Database
from app.database.queries import (
    get_active_accounts, delete_account, delete_institution,
)
from app.ui.import_dialog import ImportDialog

_ROLE_ID   = Qt.ItemDataRole.UserRole        # integer PK (account.id or plaid_items.id)
_ROLE_TYPE = Qt.ItemDataRole.UserRole + 1    # "account" or "institution"


class AccountsTab(QWidget):
    resync_account_requested = pyqtSignal(int)   # account_id

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        layout = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        btn_import       = QPushButton("Import Statements…")
        self._btn_resync = QPushButton("Reprocess Account")
        btn_remove       = QPushButton("Remove Selected")
        self._btn_resync.setEnabled(False)
        btn_import.clicked.connect(self._import_statements)
        self._btn_resync.clicked.connect(self._resync_selected)
        btn_remove.clicked.connect(self._remove_selected)
        toolbar.addWidget(btn_import)
        toolbar.addWidget(self._btn_resync)
        toolbar.addWidget(btn_remove)
        toolbar.addStretch()
        layout.addLayout(toolbar)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Account", "Type", "Balance", "Last Updated"])
        self._tree.setColumnWidth(0, 260)
        self._tree.setColumnWidth(1, 120)
        self._tree.setColumnWidth(2, 120)
        self._tree.currentItemChanged.connect(self._on_selection_changed)
        self._tree.itemDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self._tree)

    def refresh(self):
        self._tree.clear()
        df = get_active_accounts(self.db)
        if df.empty:
            return

        institutions: dict[str, QTreeWidgetItem] = {}
        for _, row in df.iterrows():
            inst = row["institution_name"]
            if inst not in institutions:
                parent_item = QTreeWidgetItem(self._tree, [inst])
                parent_item.setExpanded(True)
                parent_item.setData(0, _ROLE_ID,   int(row["plaid_item_id"]))
                parent_item.setData(0, _ROLE_TYPE, "institution")
                institutions[inst] = parent_item

            balance = row["current_balance"]
            if balance is None:
                bal_str = "—"
            elif row["type"] == "credit":
                bal_str = f"-${abs(balance):,.2f}"
            elif row["type"] == "depository":
                bal_str = f"${abs(balance):,.2f}"
            else:
                bal_str = f"${abs(balance):,.2f}"
            updated = str(row["last_updated"])[:10] if row["last_updated"] else "—"
            child = QTreeWidgetItem(institutions[inst], [
                row["name"], f"{row['type']}/{row['subtype'] or ''}", bal_str, updated
            ])
            child.setData(0, _ROLE_ID,   int(row["id"]))
            child.setData(0, _ROLE_TYPE, "account")

    def _on_double_click(self, item, _column):
        if item is None or item.data(0, _ROLE_TYPE) != "account":
            return
        account_id = int(item.data(0, _ROLE_ID))
        self._edit_balance(account_id, item.text(0))

    def _edit_balance(self, account_id: int, account_name: str) -> None:
        row = self.db.fetchone(
            "SELECT current_balance FROM silver.accounts WHERE id = ?", [account_id]
        )
        current = row[0] if row and row[0] is not None else 0.0

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Edit Balance — {account_name}")
        form = QFormLayout(dlg)

        spin = QDoubleSpinBox()
        spin.setRange(0, 10_000_000)
        spin.setDecimals(2)
        spin.setPrefix("$")
        spin.setValue(abs(current))
        form.addRow("Current Balance (amount owed):", spin)
        form.addRow(QLabel("<small>For credit cards, enter what you currently owe.</small>"))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_balance = spin.value()
            self.db.execute(
                "UPDATE silver.accounts SET current_balance = ?, last_updated = now() WHERE id = ?",
                [new_balance, account_id],
            )
            self.refresh()

    def _on_selection_changed(self, current, _previous):
        is_account = (
            current is not None and
            current.data(0, _ROLE_TYPE) == "account"
        )
        self._btn_resync.setEnabled(is_account)

    def _resync_selected(self):
        item = self._tree.currentItem()
        if item is None or item.data(0, _ROLE_TYPE) != "account":
            return
        self.resync_account_requested.emit(int(item.data(0, _ROLE_ID)))

    def _import_statements(self):
        dlg = ImportDialog(self.db, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh()

    def _remove_selected(self):
        item = self._tree.currentItem()
        if item is None:
            return

        row_type = item.data(0, _ROLE_TYPE)
        row_id   = item.data(0, _ROLE_ID)
        if row_id is None:
            return

        if row_type == "institution":
            name         = item.text(0)
            child_count  = item.childCount()
            reply = QMessageBox.warning(
                self, "Remove Institution",
                f"Permanently delete {name} and all {child_count} account(s)?\n\n"
                "This will delete all transactions and balance history for these accounts.\n"
                "This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Yes:
                delete_institution(self.db, row_id)
                self.refresh()

        elif row_type == "account":
            name  = item.text(0)
            inst  = item.parent().text(0) if item.parent() else ""
            reply = QMessageBox.warning(
                self, "Remove Account",
                f"Permanently delete {inst} — {name}?\n\n"
                "This will delete all transactions and balance history for this account.\n"
                "This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Yes:
                delete_account(self.db, row_id)
                self.refresh()
