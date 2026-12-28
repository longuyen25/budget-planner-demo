from datetime import date

import pandas as pd
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QTableWidget, QTableWidgetItem, QHeaderView, QSplitter,
    QSizePolicy, QAbstractItemView, QTabWidget,
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont

from app.database.connection import Database
from app.analysis.categorizer import CATEGORY_GROUPS as _CATEGORY_GROUPS


# ── Date helpers ──────────────────────────────────────────────────────────────

def _prev_month(d: date) -> date:
    return date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)


def _next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _months_before(d: date, n: int) -> date:
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


# ── Cell factory ──────────────────────────────────────────────────────────────

def _cell(text: str, align_right: bool = False, bold: bool = False,
          fg: str | None = None, bg: QColor | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(str(text))
    if align_right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if bold:
        f = QFont()
        f.setBold(True)
        item.setFont(f)
    if bg:
        item.setBackground(bg)
        item.setForeground(QColor(fg if fg else "#000000"))
    elif fg:
        item.setForeground(QColor(fg))
    return item


# ── Tab ───────────────────────────────────────────────────────────────────────

class ExpensesTab(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        today = date.today()
        self._month = date(today.year, today.month, 1)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 12)
        outer.setSpacing(8)

        sub_tabs = QTabWidget()
        outer.addWidget(sub_tabs)

        grid_tab = QWidget()
        self._build_monthly_grid(grid_tab)
        sub_tabs.addTab(grid_tab, "Monthly Grid")

        month_detail = QWidget()
        self._build_month_detail(month_detail)
        sub_tabs.addTab(month_detail, "Month Detail")

    def _build_month_detail(self, parent: QWidget):
        outer = QVBoxLayout(parent)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.setSpacing(8)

        # ── Month nav + KPI bar ───────────────────────────────────────────────
        header = QHBoxLayout()

        self._prev_btn = QPushButton("◀")
        self._prev_btn.setFixedWidth(28)
        self._prev_btn.setStyleSheet("padding: 6px 0;")
        self._prev_btn.clicked.connect(self._go_prev)

        self._month_lbl = QLabel("")
        mf = self._month_lbl.font()
        mf.setPointSize(14)
        mf.setBold(True)
        self._month_lbl.setFont(mf)
        self._month_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._month_lbl.setMinimumWidth(160)

        self._next_btn = QPushButton("▶")
        self._next_btn.setFixedWidth(28)
        self._next_btn.setStyleSheet("padding: 6px 0;")
        self._next_btn.clicked.connect(self._go_next)

        header.addWidget(self._prev_btn)
        header.addWidget(self._month_lbl)
        header.addWidget(self._next_btn)
        header.addSpacing(20)

        self._kpi_total   = self._make_kpi("Total Expenses", "—")
        self._kpi_income  = self._make_kpi("% of Income", "—")
        self._kpi_mom     = self._make_kpi("vs Last Month", "—")
        self._kpi_avg     = self._make_kpi("vs 3-Mo Avg", "—")
        self._kpi_largest = self._make_kpi("Largest Transaction", "—")

        for kpi in (self._kpi_total, self._kpi_income, self._kpi_mom,
                    self._kpi_avg, self._kpi_largest):
            header.addWidget(kpi)

        header.addStretch()
        outer.addLayout(header)

        # ── Splitter: category table | transaction detail ─────────────────────
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane — category table
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(4)

        cat_title = QLabel("<b>Spending by Category</b>")
        ll.addWidget(cat_title)
        cat_hint = QLabel("Click a row to see its transactions →")
        cat_hint.setStyleSheet("color: #6e6e73; font-size: 10px;")
        ll.addWidget(cat_hint)

        self._cat_table = QTableWidget(0, 8)
        self._cat_table.setHorizontalHeaderLabels([
            "Category", "This Month", "Last Month", "MoM Change",
            "3-Mo Avg", "% of Total", "% of Income", "Txns",
        ])
        self._cat_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in range(1, 8):
            self._cat_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)
        self._cat_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._cat_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._cat_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._cat_table.setAlternatingRowColors(True)
        self._cat_table.verticalHeader().setVisible(False)
        self._cat_table.itemSelectionChanged.connect(self._on_category_selected)
        ll.addWidget(self._cat_table)
        splitter.addWidget(left)

        # Right pane — transaction detail
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(4)

        self._txn_hdr = QLabel("<b>Transactions</b>")
        rl.addWidget(self._txn_hdr)
        self._txn_hint = QLabel("Select a category on the left.")
        self._txn_hint.setStyleSheet("color: #6e6e73; font-size: 10px;")
        rl.addWidget(self._txn_hint)

        self._txn_table = QTableWidget(0, 5)
        self._txn_table.setHorizontalHeaderLabels(
            ["Date", "Merchant", "Amount", "Account", "Category"])
        self._txn_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for i in (0, 2, 3, 4):
            self._txn_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)
        self._txn_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._txn_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._txn_table.setAlternatingRowColors(True)
        self._txn_table.verticalHeader().setVisible(False)
        rl.addWidget(self._txn_table)

        self._txn_summary = QLabel("")
        self._txn_summary.setStyleSheet("font-size: 11px; color: #555; padding: 4px 0;")
        rl.addWidget(self._txn_summary)

        splitter.addWidget(right)
        splitter.setSizes([520, 400])
        outer.addWidget(splitter, stretch=1)

    # ── Monthly grid tab ─────────────────────────────────────────────────────

    def _build_monthly_grid(self, parent: QWidget):
        outer = QVBoxLayout(parent)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.setSpacing(6)

        title = QLabel("<b>Expenses by Category, Month by Month</b>")
        outer.addWidget(title)
        hint = QLabel("Last 12 months with data. Categories sorted by total spend. "
                       "Click a row to see it broken down by merchant →")
        hint.setStyleSheet("color: #6e6e73; font-size: 10px;")
        outer.addWidget(hint)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)

        self._grid_table = QTableWidget(0, 0)
        self._grid_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._grid_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._grid_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._grid_table.setAlternatingRowColors(True)
        self._grid_table.verticalHeader().setVisible(False)
        self._grid_table.itemSelectionChanged.connect(self._on_grid_category_selected)
        ll.addWidget(self._grid_table)
        splitter.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(4)

        self._grid_merchant_hdr = QLabel("<b>By Merchant</b>")
        rl.addWidget(self._grid_merchant_hdr)
        self._grid_merchant_hint = QLabel("Click a category on the left.")
        self._grid_merchant_hint.setStyleSheet("color: #6e6e73; font-size: 10px;")
        rl.addWidget(self._grid_merchant_hint)

        self._grid_merchant_table = QTableWidget(0, 3)
        self._grid_merchant_table.setHorizontalHeaderLabels(["Merchant", "Txns", "Total"])
        self._grid_merchant_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        for i in (1, 2):
            self._grid_merchant_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)
        self._grid_merchant_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._grid_merchant_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._grid_merchant_table.setAlternatingRowColors(True)
        self._grid_merchant_table.verticalHeader().setVisible(False)
        rl.addWidget(self._grid_merchant_table)

        splitter.addWidget(right)
        splitter.setSizes([620, 350])
        outer.addWidget(splitter, stretch=1)

        self._grid_cutoff = None

    def _load_monthly_grid(self, lookback_months: int = 12):
        cutoff = _months_before(date(self._month.year, self._month.month, 1), lookback_months - 1)
        self._grid_cutoff = cutoff
        self._grid_merchant_table.setRowCount(0)
        self._grid_merchant_hdr.setText("<b>By Merchant</b>")
        self._grid_merchant_hint.setText("Click a category on the left.")

        df = self.db.df("""
            SELECT month, category, total
            FROM gold.category_spend
            WHERE month >= ?
            ORDER BY month
        """, [cutoff])

        self._grid_table.setRowCount(0)
        self._grid_table.setColumnCount(0)
        if df.empty:
            return

        pivot = df.pivot_table(index="category", columns="month", values="total",
                                aggfunc="sum", fill_value=0.0)
        months = sorted(pivot.columns)
        pivot = pivot[months]
        pivot["__total__"] = pivot.sum(axis=1)
        totals_row = pivot.sum(axis=0)

        # Group related categories under a parent "section" row. Anything not
        # listed here just shows up as its own standalone row, same as before.
        group_of = {}
        for group, members in _CATEGORY_GROUPS.items():
            for m in members:
                group_of[m] = group

        blocks = []  # list of (block_total, kind, payload)
        seen_groups = set()
        for category in pivot.index:
            group = group_of.get(category)
            if group is None:
                blocks.append((pivot.loc[category, "__total__"], "row", category))
            elif group not in seen_groups:
                seen_groups.add(group)
                members = [c for c in _CATEGORY_GROUPS[group] if c in pivot.index]
                group_total = pivot.loc[members, "__total__"].sum()
                children = sorted(members, key=lambda c: -pivot.loc[c, "__total__"])
                blocks.append((group_total, "group", (group, children)))
        blocks.sort(key=lambda b: -b[0])

        month_labels = [pd.Timestamp(m).strftime("%b %Y") for m in months]
        headers = ["Category"] + month_labels + ["Total"]

        self._grid_table.setColumnCount(len(headers))
        self._grid_table.setHorizontalHeaderLabels(headers)
        self._grid_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for i in range(1, len(headers)):
            self._grid_table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)

        def fmt(v: float) -> str:
            return f"${v:,.0f}" if v else "—"

        GROUP_BG = QColor(240, 240, 240)

        self._grid_table.setRowCount(0)

        def add_row(label: str, row: "pd.Series", categories: list, indent: bool = False,
                    bold: bool = False, bg: QColor | None = None):
            r = self._grid_table.rowCount()
            self._grid_table.insertRow(r)
            text = f"      {label}" if indent else label
            cat_item = _cell(text, bold=bold, bg=bg)
            cat_item.setData(Qt.ItemDataRole.UserRole, categories)
            self._grid_table.setItem(r, 0, cat_item)
            for c, m in enumerate(months, start=1):
                val = fmt(row[m])
                self._grid_table.setItem(r, c, _cell(val, align_right=True, bold=bold, bg=bg))
            self._grid_table.setItem(r, len(headers) - 1,
                                      _cell(fmt(row["__total__"]), align_right=True, bold=True, bg=bg))

        for _, kind, payload in blocks:
            if kind == "row":
                category = payload
                add_row(category, pivot.loc[category], [category])
            else:
                group, children = payload
                group_row = pivot.loc[children].sum(axis=0)
                add_row(group, group_row, children, bold=True, bg=GROUP_BG)
                for child in children:
                    add_row(child, pivot.loc[child], [child], indent=True)

        r = self._grid_table.rowCount()
        self._grid_table.insertRow(r)
        self._grid_table.setItem(r, 0, _cell("TOTAL", bold=True))
        for c, m in enumerate(months, start=1):
            self._grid_table.setItem(r, c, _cell(fmt(totals_row[m]), align_right=True, bold=True))
        self._grid_table.setItem(r, len(headers) - 1,
                                  _cell(fmt(totals_row["__total__"]), align_right=True, bold=True))

    def _on_grid_category_selected(self):
        row_idx = self._grid_table.currentRow()
        if row_idx < 0:
            return
        cat_item = self._grid_table.item(row_idx, 0)
        if not cat_item:
            return
        categories = cat_item.data(Qt.ItemDataRole.UserRole)
        if not categories or self._grid_cutoff is None:
            return

        label = cat_item.text().strip()
        placeholders = ",".join("?" for _ in categories)
        df = self.db.df(f"""
            SELECT COALESCE(t.merchant_name, t.name) AS merchant,
                   COUNT(*) AS n, SUM(t.amount) AS total
            FROM silver.transactions t
            WHERE t.date >= ?
              AND NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
              AND COALESCE(t.user_category, t.category_primary, 'Other') IN ({placeholders})
            GROUP BY 1
            ORDER BY total DESC
        """, [self._grid_cutoff, *categories])

        self._grid_merchant_hdr.setText(f"<b>By Merchant — {label}</b>")
        self._grid_merchant_table.setRowCount(0)
        if df.empty:
            self._grid_merchant_hint.setText("No transactions found.")
            return
        self._grid_merchant_hint.setText(f"Last 12 months, sorted by total.")

        for _, row in df.iterrows():
            r = self._grid_merchant_table.rowCount()
            self._grid_merchant_table.insertRow(r)
            self._grid_merchant_table.setItem(r, 0, _cell(str(row["merchant"])))
            self._grid_merchant_table.setItem(r, 1, _cell(str(int(row["n"])), align_right=True))
            self._grid_merchant_table.setItem(
                r, 2, _cell(f"${float(row['total']):,.2f}", align_right=True, bold=True))

    # ── KPI helpers ───────────────────────────────────────────────────────────

    def _make_kpi(self, title: str, value: str) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame.setStyleSheet(
            """
            QFrame {
                background: rgba(255, 255, 255, 150);
                border: 1px solid rgba(255, 255, 255, 200);
                border-radius: 12px;
            }
            """
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(1)
        t = QLabel(title)
        t.setStyleSheet("color: #6e6e73; font-size: 9px; font-weight: 500; border: none; background: transparent;")
        v = QLabel(value)
        v.setStyleSheet("font-size: 13px; font-weight: 700; color: #1d1d1f; border: none; background: transparent;")
        v.setObjectName("kpi_value")
        layout.addWidget(t)
        layout.addWidget(v)
        frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        return frame

    def _set_kpi(self, frame: QFrame, value: str, color: str = "#1d1d1f"):
        lbl = frame.findChild(QLabel, "kpi_value")
        if lbl:
            lbl.setText(value)
            lbl.setStyleSheet(
                f"font-size: 13px; font-weight: 700; color: {color}; border: none; background: transparent;")

    # ── Navigation ────────────────────────────────────────────────────────────

    def _go_prev(self):
        self._month = _prev_month(self._month)
        self._clear_txn_pane()
        self.refresh()

    def _go_next(self):
        self._month = _next_month(self._month)
        self._clear_txn_pane()
        self.refresh()

    def _clear_txn_pane(self):
        self._txn_table.setRowCount(0)
        self._txn_hdr.setText("<b>Transactions</b>")
        self._txn_hint.setText("Select a category on the left.")
        self._txn_summary.setText("")

    # ── Main refresh ──────────────────────────────────────────────────────────

    def refresh(self):
        self._month_lbl.setText(self._month.strftime("%B %Y"))
        today_month = date(date.today().year, date.today().month, 1)
        self._next_btn.setEnabled(self._month < today_month)
        try:
            self._load_categories()
        except Exception as e:
            import traceback
            self._cat_table.setRowCount(1)
            self._cat_table.setItem(0, 0, _cell(f"Error loading data: {e}", fg="#c62828"))
            traceback.print_exc()
        try:
            self._load_monthly_grid()
        except Exception as e:
            import traceback
            self._grid_table.setRowCount(1)
            self._grid_table.setColumnCount(1)
            self._grid_table.setHorizontalHeaderLabels(["Error"])
            self._grid_table.setItem(0, 0, _cell(f"Error loading data: {e}", fg="#c62828"))
            traceback.print_exc()

    # ── Category table ────────────────────────────────────────────────────────

    def _load_categories(self):
        m = self._month
        prev = _prev_month(m)
        avg_start = _months_before(m, 3)

        cur_df = self.db.df(
            "SELECT category, total, transaction_count FROM gold.category_spend WHERE month = ?",
            [m])

        prev_df = self.db.df(
            "SELECT category, total AS last_month FROM gold.category_spend WHERE month = ?",
            [prev])

        avg_df = self.db.df("""
            SELECT category, AVG(total) AS avg_3mo
            FROM gold.category_spend
            WHERE month >= ? AND month < ?
            GROUP BY category
        """, [avg_start, m])

        summary_row = self.db.fetchone(
            "SELECT income, expenses FROM gold.monthly_summary WHERE month = ?", [m])
        income    = float(summary_row[0]) if summary_row and summary_row[0] else 0.0
        total_exp = float(summary_row[1]) if summary_row and summary_row[1] else 0.0

        prev_summary = self.db.fetchone(
            "SELECT expenses FROM gold.monthly_summary WHERE month = ?", [prev])
        prev_total = float(prev_summary[0]) if prev_summary and prev_summary[0] else 0.0

        avg_summary = self.db.fetchone("""
            SELECT AVG(expenses) FROM gold.monthly_summary
            WHERE month >= ? AND month < ?
        """, [avg_start, m])
        avg_total = float(avg_summary[0]) if avg_summary and avg_summary[0] else 0.0

        # Largest single expense this month
        largest_row = self.db.fetchone("""
            SELECT t.amount, COALESCE(t.merchant_name, t.name)
            FROM silver.transactions t
            WHERE t.date >= ? AND t.date < ?
              AND NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
            ORDER BY t.amount DESC
            LIMIT 1
        """, [m, _next_month(m)])
        largest_amt = float(largest_row[0]) if largest_row and largest_row[0] else 0.0
        largest_who = largest_row[1] if largest_row and largest_row[1] else ""

        # ── KPIs ──────────────────────────────────────────────────────────────
        self._set_kpi(self._kpi_total, f"${total_exp:,.2f}",
                      "#c62828" if income > 0 and total_exp > income else "#111")

        if income > 0:
            pct = total_exp / income * 100
            self._set_kpi(self._kpi_income, f"{pct:.1f}%",
                          "#c62828" if pct > 100 else "#f57c00" if pct > 85 else "#2e7d32")
        else:
            self._set_kpi(self._kpi_income, "—")

        if prev_total > 0:
            d = total_exp - prev_total
            self._set_kpi(self._kpi_mom, f"{'+'if d>0 else ''}${d:,.0f}",
                          "#c62828" if d > 0 else "#2e7d32")
        else:
            self._set_kpi(self._kpi_mom, "—")

        if avg_total > 0:
            d = total_exp - avg_total
            self._set_kpi(self._kpi_avg, f"{'+'if d>0 else ''}${d:,.0f}",
                          "#c62828" if d > 0 else "#2e7d32")
        else:
            self._set_kpi(self._kpi_avg, "—")

        if largest_amt > 0:
            who = (largest_who[:18] + "…") if len(largest_who) > 20 else largest_who
            self._set_kpi(self._kpi_largest, f"${largest_amt:,.2f}  {who}")
        else:
            self._set_kpi(self._kpi_largest, "—")

        # ── Merge category data ────────────────────────────────────────────────
        if cur_df.empty:
            self._cat_table.setRowCount(0)
            return

        merged = (cur_df
                  .merge(prev_df, on="category", how="left")
                  .merge(avg_df,  on="category", how="left"))
        merged["last_month"] = merged["last_month"].fillna(0.0)
        merged["avg_3mo"]    = merged["avg_3mo"].fillna(0.0)
        merged["mom_change"] = merged["total"] - merged["last_month"]
        merged["pct_total"]  = (merged["total"] / total_exp * 100) if total_exp > 0 else 0.0
        merged["pct_income"] = (merged["total"] / income * 100) if income > 0 else float("nan")
        merged = merged.sort_values("total", ascending=False).reset_index(drop=True)
        self._cat_data = merged

        # ── Populate table ────────────────────────────────────────────────────
        self._cat_table.setRowCount(0)
        self._cat_table.blockSignals(True)

        AMBER = QColor(255, 240, 210)

        for _, row in merged.iterrows():
            r = self._cat_table.rowCount()
            self._cat_table.insertRow(r)

            this_mo  = float(row["total"])
            avg_3mo  = float(row["avg_3mo"])
            mom      = float(row["mom_change"])
            last_mo  = float(row["last_month"])

            # Trend vs 3-month average
            if avg_3mo > 0:
                diff_pct = (this_mo - avg_3mo) / avg_3mo * 100
                trend, trend_color = (
                    ("↑", "#c62828") if diff_pct > 5 else
                    ("↓", "#2e7d32") if diff_pct < -5 else
                    ("→", "#888888")
                )
            else:
                trend, trend_color = "•", "#888888"

            # Amber highlight if meaningfully over average
            row_bg = (AMBER if avg_3mo > 0
                      and this_mo > avg_3mo * 1.2
                      and (this_mo - avg_3mo) > 50
                      else None)

            mom_str   = (f"+${mom:,.2f}" if mom > 0 else
                         f"-${abs(mom):,.2f}" if mom < 0 else "—")
            mom_color = "#c62828" if mom > 10 else "#2e7d32" if mom < -10 else "#888888"

            pct_inc = row["pct_income"]
            pct_inc_str = f"{pct_inc:.1f}%" if not pd.isna(pct_inc) else "—"
            avg_str  = f"${avg_3mo:,.2f}" if avg_3mo > 0 else "—"
            last_str = f"${last_mo:,.2f}" if last_mo > 0 else "—"

            cat_item = _cell(f"{trend}  {row['category']}", bg=row_bg,
                             fg=trend_color if not row_bg else None)
            cat_item.setData(Qt.ItemDataRole.UserRole, row["category"])

            self._cat_table.setItem(r, 0, cat_item)
            self._cat_table.setItem(r, 1, _cell(f"${this_mo:,.2f}", align_right=True,
                                                  bold=True, bg=row_bg))
            self._cat_table.setItem(r, 2, _cell(last_str, align_right=True, bg=row_bg))
            self._cat_table.setItem(r, 3, _cell(mom_str, align_right=True,
                                                  fg=mom_color if not row_bg else None,
                                                  bg=row_bg))
            self._cat_table.setItem(r, 4, _cell(avg_str, align_right=True, bg=row_bg))
            self._cat_table.setItem(r, 5, _cell(f"{float(row['pct_total']):.1f}%",
                                                  align_right=True, bg=row_bg))
            self._cat_table.setItem(r, 6, _cell(pct_inc_str, align_right=True, bg=row_bg))
            self._cat_table.setItem(r, 7, _cell(str(int(row["transaction_count"])),
                                                  align_right=True, bg=row_bg))

        # Totals row
        r = self._cat_table.rowCount()
        self._cat_table.insertRow(r)
        mom_total     = total_exp - prev_total
        mom_total_str = (f"+${mom_total:,.2f}" if mom_total > 0 else
                         f"-${abs(mom_total):,.2f}" if mom_total < 0 else "—")
        pct_inc_total = f"{total_exp/income*100:.1f}%" if income > 0 else "—"
        total_txns    = int(merged["transaction_count"].sum())

        self._cat_table.setItem(r, 0, _cell("TOTAL", bold=True))
        self._cat_table.setItem(r, 1, _cell(f"${total_exp:,.2f}",  align_right=True, bold=True))
        self._cat_table.setItem(r, 2, _cell(f"${prev_total:,.2f}" if prev_total else "—",
                                             align_right=True, bold=True))
        self._cat_table.setItem(r, 3, _cell(mom_total_str, align_right=True, bold=True,
                                             fg="#c62828" if mom_total > 0 else "#2e7d32"))
        self._cat_table.setItem(r, 4, _cell(f"${avg_total:,.2f}" if avg_total else "—",
                                             align_right=True, bold=True))
        self._cat_table.setItem(r, 5, _cell("100.0%",      align_right=True, bold=True))
        self._cat_table.setItem(r, 6, _cell(pct_inc_total, align_right=True, bold=True))
        self._cat_table.setItem(r, 7, _cell(str(total_txns), align_right=True, bold=True))

        self._cat_table.blockSignals(False)

    # ── Category selection → transaction drill-down ───────────────────────────

    def _on_category_selected(self):
        row_idx = self._cat_table.currentRow()
        if row_idx < 0:
            return
        cat_item = self._cat_table.item(row_idx, 0)
        if not cat_item:
            return
        category = cat_item.data(Qt.ItemDataRole.UserRole)
        if not category:
            return  # totals row has no UserRole data
        self._load_transactions(category)

    def _load_transactions(self, category: str):
        m = self._month
        nxt = _next_month(m)

        df = self.db.df("""
            SELECT
                t.date,
                COALESCE(t.merchant_name, t.name)                          AS merchant,
                t.amount,
                COALESCE(a.name, 'Unknown')                                AS account,
                COALESCE(t.user_category, t.category_primary, 'Other')    AS category
            FROM silver.transactions t
            LEFT JOIN silver.accounts a ON t.account_id = a.id
            WHERE COALESCE(t.user_category, t.category_primary, 'Other') = ?
              AND t.date >= ? AND t.date < ?
              AND NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
            ORDER BY t.amount DESC, t.date DESC
        """, [category, m, nxt])

        self._txn_hdr.setText(f"<b>Transactions — {category}</b>")
        self._txn_hint.setText("")
        self._txn_table.setRowCount(0)
        self._txn_summary.setText("")

        if df.empty:
            self._txn_hint.setText("No transactions found for this category this month.")
            return

        for _, row in df.iterrows():
            r = self._txn_table.rowCount()
            self._txn_table.insertRow(r)
            self._txn_table.setItem(r, 0, _cell(str(row["date"])))
            self._txn_table.setItem(r, 1, _cell(str(row["merchant"])))
            self._txn_table.setItem(r, 2, _cell(f"${float(row['amount']):,.2f}",
                                                  align_right=True, bold=True))
            self._txn_table.setItem(r, 3, _cell(str(row["account"])))
            self._txn_table.setItem(r, 4, _cell(str(row["category"])))

        total   = float(df["amount"].sum())
        count   = len(df)
        avg     = total / count
        largest = float(df["amount"].max())
        self._txn_summary.setText(
            f"{count} transactions  ·  Total: ${total:,.2f}  ·  "
            f"Avg: ${avg:,.2f}  ·  Largest: ${largest:,.2f}"
        )
