"""
Simplified cash-in vs cash-out view.

Three kinds of rows feed the totals:
  - Manual line items (cash_flow_items table) - income, and fixed/discretionary
    costs that aren't derivable from transactions (a planned payment, a budget
    target, an unconfirmed subscription).
  - Auto-detected recurring bills (recurring.py) - real merchants that repeat on
    a monthly-ish cadence, refreshed live from silver.transactions. Dismissible if
    something (a one-time purchase, a habit) clusters like a bill but isn't one.
  - Auto-detected category averages (category_averages.py) - running monthly net
    average for groceries+dining, golf, and bowling, refunds netted out automatically.
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QScrollArea,
    QPushButton, QDialog, QFormLayout, QLineEdit, QDoubleSpinBox, QCheckBox,
    QDialogButtonBox, QSizePolicy, QApplication, QTableWidget, QTableWidgetItem,
    QGridLayout,
)
from PyQt6.QtCore import Qt, QEventLoop, pyqtSignal
import pandas as pd

from app.database.connection import Database
from app.database.queries import (
    get_cash_flow_items, add_cash_flow_item, update_cash_flow_item, delete_cash_flow_item,
    get_setting,
)
from app.analysis.recurring import RecurringDetector, dismiss_merchant, normalize_merchant
from app.analysis.category_averages import compute_category_averages
from app.analysis.llm_summary import summarize_cash_flow, OllamaUnavailable
from app.ui.widgets.chart_canvas import ChartCanvas

_DONUT_COLORS = [
    "#1565c0", "#00838f", "#2e7d32", "#e65100", "#6a1b9a",
    "#c62828", "#ad1457", "#558b2f", "#4527a0", "#37474f",
    "#f9a825", "#6d4c41", "#00acc1", "#ec407a", "#9e9d24", "#7e57c2",
]

# Keyword -> bucket for grouping the cash-out bar chart. Checked in order, first
# match wins, so put more specific keywords before generic ones.
_CATEGORY_KEYWORDS = [
    ("Debt Payment Plan", ["debt payment plan", "interest"]),
    ("Auto", ["car payment", "auto"]),
    ("Housing & Loans", ["heloc", "hoa", "mortgage", "rent"]),
    ("Kids & Education", ["daycare", "tuition", "school", "kids"]),
    ("Utilities", ["electric", "water", "internet", "gas co", "comcast", "xfinity", "at&t", "phone bill", "utilities"]),
    ("Insurance", ["insurance"]),
    ("Pet", ["pet"]),
    ("Savings & Investments", ["emergency savings", "college savings"]),
    ("Entertainment", ["entertainment", "spotify", "netflix", "hulu", "youtube"]),
    ("Subscriptions & Services", ["apple.com", "adobe", "subscriptions"]),
    ("Food", ["food", "groceries", "dining"]),
    ("Transport", ["transport"]),
    ("Shopping", ["shopping"]),
    ("Healthcare", ["healthcare"]),
    ("Hobbies", ["golf", "bowling", "hobbies", "hobby"]),
]
_DEFAULT_CATEGORY = "Other Discretionary"


def _categorize(label: str) -> str:
    low = label.lower()
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(k in low for k in keywords):
            return category
    return _DEFAULT_CATEGORY


def _section_header(text: str) -> QLabel:
    lbl = QLabel(text)
    f = lbl.font()
    f.setBold(True)
    f.setPointSize(12)
    lbl.setFont(f)
    return lbl


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-size: 11px;")  # no color override - see _ai_summary_label
    lbl.setWordWrap(True)
    return lbl


class _ItemDialog(QDialog):
    """Add/edit a manual cash flow line item."""

    def __init__(self, label="", amount=0.0, is_estimate=False, notes="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Cash Flow Item")
        form = QFormLayout(self)

        self.label_edit = QLineEdit(label)
        self.amount_edit = QDoubleSpinBox()
        self.amount_edit.setRange(0, 1_000_000)
        self.amount_edit.setDecimals(2)
        self.amount_edit.setValue(amount)
        self.estimate_check = QCheckBox("This is an estimate / not confirmed")
        self.estimate_check.setChecked(is_estimate)
        self.notes_edit = QLineEdit(notes or "")

        form.addRow("Label", self.label_edit)
        form.addRow("Monthly amount", self.amount_edit)
        form.addRow("", self.estimate_check)
        form.addRow("Notes", self.notes_edit)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self):
        return (
            self.label_edit.text().strip(),
            self.amount_edit.value(),
            self.estimate_check.isChecked(),
            self.notes_edit.text().strip() or None,
        )


class _RowWidget(QFrame):
    def __init__(self, label: str, amount_text: str, is_estimate: bool, notes: str,
                 on_edit=None, on_delete=None, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)

        text = f"{label}"
        if is_estimate:
            text += " <i style='color:#e65100;'>(estimate)</i>"
        name_label = QLabel(text)
        name_label.setMinimumWidth(180)
        name_label.setToolTip(notes or "")

        amt_label = QLabel(amount_text)
        amt_label.setMinimumWidth(100)
        amt_label.setAlignment(Qt.AlignmentFlag.AlignRight)

        layout.addWidget(name_label)
        layout.addWidget(amt_label)
        layout.addStretch()

        if on_edit:
            btn_edit = QPushButton("Edit")
            btn_edit.clicked.connect(on_edit)
            layout.addWidget(btn_edit)
        if on_delete:
            btn_del = QPushButton("Delete" if on_edit else "Dismiss")
            btn_del.setStyleSheet("color: #c62828;")
            btn_del.clicked.connect(on_delete)
            layout.addWidget(btn_del)


class _LegendEntry(QWidget):
    """One clickable color-swatch + label pair in the legend grid below the chart -
    clicking it drives the same drilldown table as clicking the chart segment."""
    clicked = pyqtSignal()

    def __init__(self, color: str, text: str, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        swatch = QLabel()
        swatch.setFixedSize(12, 12)
        swatch.setStyleSheet(f"background-color: {color}; border-radius: 2px;")
        label = QLabel(text)
        label.setStyleSheet("font-size: 11px;")
        layout.addWidget(swatch)
        layout.addWidget(label)
        layout.addStretch()
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event):
        self.clicked.emit()
        super().mousePressEvent(event)


class CashFlowTab(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        outer = QVBoxLayout(self)

        header = QHBoxLayout()
        header.addWidget(_section_header("Cash Flow"))
        header.addStretch()
        self._btn_summarize = QPushButton("🤖 Summarize")
        self._btn_summarize.setToolTip("Generate a plain-English summary using a local LLM (Ollama)")
        self._btn_summarize.clicked.connect(self._summarize)
        header.addWidget(self._btn_summarize)
        btn_refresh = QPushButton("↻ Refresh")
        btn_refresh.clicked.connect(self.refresh)
        header.addWidget(btn_refresh)
        outer.addLayout(header)
        outer.addWidget(_hint(
            "Auto-detected bills and category averages update from your real "
            "transactions. Manual items are estimates or plans with no matching "
            "transaction (a planned payment, a budget target, a planned purchase)."
        ))

        self._summary_label = QLabel()
        f = self._summary_label.font()
        f.setBold(True)
        f.setPointSize(13)
        self._summary_label.setFont(f)
        outer.addWidget(self._summary_label)

        self._ai_summary_label = QLabel()
        self._ai_summary_label.setWordWrap(True)
        # No hardcoded color - a fixed gray was unreadable against a dark-mode
        # background. Rely on the system palette so it adapts automatically.
        self._ai_summary_label.setStyleSheet("font-style: italic; padding: 6px 0;")
        self._ai_summary_label.hide()
        outer.addWidget(self._ai_summary_label)

        self._chart_canvas = ChartCanvas(width=10, height=4)
        self._chart_canvas.setFixedHeight(200)
        outer.addWidget(self._chart_canvas)

        # Native Qt legend instead of a matplotlib in-figure legend - a
        # bbox_to_anchor legend below the axes has to fight the canvas's fixed
        # pixel height and can overlap whatever's laid out beneath it. Plain
        # widgets in the real Qt layout can't collide with anything.
        self._legend_container = QWidget()
        self._legend_layout = QGridLayout(self._legend_container)
        self._legend_layout.setContentsMargins(8, 2, 8, 8)
        self._legend_layout.setHorizontalSpacing(16)
        outer.addWidget(self._legend_container)

        bottom_row = QHBoxLayout()

        segment_panel = QVBoxLayout()
        self._segment_header = QLabel("Click a chart section to see its transactions")
        self._segment_header.setWordWrap(True)
        segment_panel.addWidget(self._segment_header)
        self._segment_table = QTableWidget(0, 4)
        self._segment_table.setHorizontalHeaderLabels(["Date", "Merchant", "Category", "Amount"])
        self._segment_table.horizontalHeader().setStretchLastSection(True)
        self._segment_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._segment_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        segment_panel.addWidget(self._segment_table)
        bottom_row.addLayout(segment_panel, stretch=1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        self._layout = QVBoxLayout(inner)
        scroll.setWidget(inner)
        bottom_row.addWidget(scroll, stretch=1)

        outer.addLayout(bottom_row)

    def refresh(self):
        while self._layout.count():
            child = self._layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        items = get_cash_flow_items(self.db)
        if "section" not in items.columns:
            items = items.reindex(columns=["id", "section", "label", "monthly_amount",
                                            "is_estimate", "notes", "sort_order"])
        income_items = items[items["section"] == "income"]
        fixed_manual = items[items["section"] == "fixed"]
        discretionary_manual = items[items["section"] == "discretionary"]

        detector = RecurringDetector(self.db)
        recurring = detector.detect_recurring()
        cat_avgs = compute_category_averages(self.db, exclude_ids=detector.claimed_transaction_ids())

        earner1_income, earner2_income = self._auto_income()
        total_in = income_items["monthly_amount"].sum() + earner1_income + earner2_income
        total_fixed = fixed_manual["monthly_amount"].sum() + sum(r.amount for r in recurring)
        total_discretionary = (
            discretionary_manual["monthly_amount"].sum()
            + sum(d["avg"] for d in cat_avgs.values())
        )
        total_out = total_fixed + total_discretionary
        net = total_in - total_out

        breakdown = (
            [(row["label"], row["monthly_amount"]) for _, row in fixed_manual.iterrows()]
            + [(r.merchant, r.amount) for r in recurring]
            + [(label, d["avg"]) for label, d in cat_avgs.items()]
            + [(row["label"], row["monthly_amount"]) for _, row in discretionary_manual.iterrows()]
        )
        income_breakdown = (
            [("Earner 1 recurring income", earner1_income), ("Earner 2 contribution", earner2_income)]
            + [(row["label"], row["monthly_amount"]) for _, row in income_items.iterrows()]
        )
        self._draw_stacked_bar(income_breakdown, breakdown, total_in, total_out)

        # Cached for _summarize() so it doesn't need to recompute everything.
        self._last_total_in = total_in
        self._last_total_out = total_out
        self._last_category_totals = {}
        for label, amount in breakdown:
            if amount > 0:
                cat = _categorize(label)
                self._last_category_totals[cat] = self._last_category_totals.get(cat, 0.0) + amount
        self._ai_summary_label.hide()

        self._layout.addWidget(_section_header("Cash In — Auto-detected (this month)"))
        self._layout.addWidget(_RowWidget(
            "Earner 1 recurring income", f"${earner1_income:,.2f}", False,
            "All real, non-transfer income this month, excluding transactions "
            "flagged one-time (bonuses, gifts, one-off reimbursements).",
        ))
        self._layout.addWidget(_RowWidget(
            "Earner 2 contribution", f"${earner2_income:,.2f}", False,
            "From the earner2_monthly_contribution setting.",
        ))

        self._layout.addWidget(_section_header("Cash In — Manual"))
        for _, row in income_items.iterrows():
            self._add_manual_row(row)
        btn_add_income = QPushButton("+ Add income item")
        btn_add_income.clicked.connect(lambda: self._add_new("income"))
        self._layout.addWidget(btn_add_income)
        self._layout.addWidget(self._total_row("Total Cash In", total_in))

        self._layout.addWidget(_section_header("Cash Out — Fixed Bills (auto-detected)"))
        for r in recurring:
            amt = (f"${r.min_amount:,.0f}–${r.max_amount:,.0f}" if r.is_variable
                   else f"${r.amount:,.2f}")
            notes = f"{r.occurrences}x on {r.account}, last {r.last_date}"
            self._layout.addWidget(_RowWidget(
                r.merchant, amt, False, notes,
                on_delete=lambda _, m=r.merchant.upper(), a=r.amount: self._dismiss(m, a),
            ))

        self._layout.addWidget(_section_header("Cash Out — Fixed Bills (manual)"))
        for _, row in fixed_manual.iterrows():
            self._add_manual_row(row)
        btn_add_fixed = QPushButton("+ Add fixed item")
        btn_add_fixed.clicked.connect(lambda: self._add_new("fixed"))
        self._layout.addWidget(btn_add_fixed)

        self._layout.addWidget(_section_header("Cash Out — Discretionary (auto-detected)"))
        for label, d in cat_avgs.items():
            notes = f"{d['count']} transactions over {d['months']} months, refunds netted"
            self._layout.addWidget(_RowWidget(
                label, f"${d['avg']:,.2f}/mo", False, notes,
            ))

        self._layout.addWidget(_section_header("Cash Out — Discretionary (manual)"))
        for _, row in discretionary_manual.iterrows():
            self._add_manual_row(row)
        btn_add_disc = QPushButton("+ Add discretionary item")
        btn_add_disc.clicked.connect(lambda: self._add_new("discretionary"))
        self._layout.addWidget(btn_add_disc)

        self._layout.addWidget(self._total_row("Total Cash Out", total_out))
        self._layout.addStretch()

        color = "#2e7d32" if net >= 0 else "#c62828"
        sign = "+" if net >= 0 else "-"
        self._summary_label.setText(
            f"Cash In ${total_in:,.2f}  −  Cash Out ${total_out:,.2f}  =  "
            f"<span style='color:{color};'>{sign}${abs(net):,.2f}/month</span>"
        )

    def _auto_income(self) -> tuple[float, float]:
        """Earner 1's recurring income this month (real, non-transfer, excluding
        transactions flagged is_one_time - bonuses, gifts, one-off reimbursements),
        and Earner 2's contribution from the earner2_monthly_contribution setting."""
        row = self.db.fetchone("""
            SELECT COALESCE(SUM(amount), 0) FROM silver.transactions
            WHERE is_income AND NOT is_transfer AND NOT is_one_time
              AND DATE_TRUNC('month', date)::DATE = DATE_TRUNC('month', CURRENT_DATE)::DATE
        """)
        earner1_income = row[0] if row else 0.0
        earner2_raw = get_setting(self.db, "earner2_monthly_contribution")
        earner2_income = float(earner2_raw) if earner2_raw else 0.0
        return earner1_income, earner2_income

    def _draw_stacked_bar(
        self, income_breakdown: list[tuple[str, float]], expense_breakdown: list[tuple[str, float]],
        total_in: float, total_out: float,
    ):
        """Two horizontal stacked bars (Cash In, Cash Out), each split into colored
        segments by source/category, with a legend below and a hover tooltip per
        segment (segments are too small to reliably fit an inline label/value)."""
        fig = self._chart_canvas.fig
        ax = self._chart_canvas.axes
        ax.clear()

        # Disconnect any handler from a prior refresh() so they don't stack up.
        if getattr(self, "_hover_cid", None) is not None:
            fig.canvas.mpl_disconnect(self._hover_cid)
            self._hover_cid = None
        if getattr(self, "_click_cid", None) is not None:
            fig.canvas.mpl_disconnect(self._click_cid)
            self._click_cid = None

        if total_in <= 0 and total_out <= 0:
            ax.text(0.5, 0.5, "No cash flow data yet", ha="center", transform=ax.transAxes)
            self._chart_canvas.draw()
            self._update_legend({}, [], {})
            return

        exp_totals: dict[str, float] = {}
        for label, amount in expense_breakdown:
            if amount <= 0:
                continue
            cat = _categorize(label)
            exp_totals[cat] = exp_totals.get(cat, 0.0) + amount
        exp_ranked = sorted(exp_totals.items(), key=lambda x: -x[1])
        inc_ranked = [(label, amt) for label, amt in income_breakdown if amt > 0]

        all_labels = [l for l, _ in inc_ranked] + [l for l, _ in exp_ranked]
        row_map = {l: 1 for l, _ in inc_ranked} | {l: 0 for l, _ in exp_ranked}
        color_map = {l: _DONUT_COLORS[i % len(_DONUT_COLORS)] for i, l in enumerate(all_labels)}

        # (y, x0, x1, label, value, denom) per segment, hit-tested on hover.
        self._hover_segments: list[tuple[float, float, float, str, float, float]] = []

        def _draw_row(y: float, items: list[tuple[str, float]], denom: float):
            left = 0.0
            for label, value in items:
                ax.barh(y, value, left=left, color=color_map[label], edgecolor="white", height=0.6)
                self._hover_segments.append((y, left, left + value, label, value, denom))
                left += value

        _draw_row(0, exp_ranked, total_out)
        _draw_row(1, inc_ranked, total_in)

        ax.set_yticks([0, 1])
        ax.set_yticklabels(["Cash Out", "Cash In"])
        axis_max = max(total_in, total_out, 1)
        ax.set_xlim(0, axis_max * 1.05)
        ax.tick_params(axis="y", labelsize=10)

        # Vertical reference line at total income - lets you see at a glance whether
        # the expense bar would fit under what comes in.
        ax.axvline(total_in, color="#2e7d32", linestyle="--", linewidth=1, alpha=0.6)

        net = total_in - total_out
        net_color = "#2e7d32" if net >= 0 else "#c62828"
        sign = "+" if net >= 0 else "-"
        ax.set_title(
            f"Cash In ${total_in:,.0f}  vs  Cash Out ${total_out:,.0f}   "
            f"({sign}${abs(net):,.0f}/mo)",
            fontsize=11, color=net_color,
        )

        self._update_legend(color_map, all_labels, row_map)

        annot = ax.annotate(
            "", xy=(0, 0), xytext=(15, 15), textcoords="offset points",
            bbox=dict(boxstyle="round", fc="#ffffe0", ec="gray", alpha=0.95),
            fontsize=9, visible=False, zorder=10,
        )

        def _on_move(event):
            if event.inaxes != ax or event.xdata is None or event.ydata is None:
                if annot.get_visible():
                    annot.set_visible(False)
                    fig.canvas.draw_idle()
                return
            for y, x0, x1, label, value, denom in self._hover_segments:
                if abs(event.ydata - y) <= 0.3 and x0 <= event.xdata <= x1:
                    pct = (value / denom * 100) if denom else 0
                    annot.xy = (event.xdata, event.ydata)
                    annot.set_text(f"{label}\n${value:,.2f} ({pct:.0f}%)")
                    annot.set_visible(True)
                    fig.canvas.draw_idle()
                    return
            if annot.get_visible():
                annot.set_visible(False)
                fig.canvas.draw_idle()

        def _on_click(event):
            if event.inaxes != ax or event.xdata is None or event.ydata is None:
                return
            for y, x0, x1, label, value, denom in self._hover_segments:
                if abs(event.ydata - y) <= 0.3 and x0 <= event.xdata <= x1:
                    self._show_segment_transactions(y, label)
                    return

        self._hover_cid = fig.canvas.mpl_connect("motion_notify_event", _on_move)
        self._click_cid = fig.canvas.mpl_connect("button_press_event", _on_click)
        self._chart_canvas.draw()

    def _update_legend(self, color_map: dict[str, str], labels: list[str], row_map: dict[str, int]):
        layout = self._legend_layout
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        cols = 4
        for i, label in enumerate(labels):
            entry = _LegendEntry(color_map[label], label)
            entry.clicked.connect(lambda r=row_map[label], l=label: self._show_segment_transactions(r, l))
            row, col = divmod(i, cols)
            layout.addWidget(entry, row, col)

    def _show_segment_transactions(self, row: float, label: str):
        """Populate the drilldown table with this month's real transactions behind
        a clicked chart segment. row==0 is a Cash Out category bucket; row==1 is a
        Cash In source. Manual placeholder items (no real transaction backing them
        yet) show an explanatory empty state instead."""
        if row == 0:
            # Mirror exactly how the chart built this bucket's total: a claimed
            # (Fixed Bill) transaction is categorized by MERCHANT name, same as
            # RecurringDetector's display_name; everything else is categorized by
            # its real category field, same as category_averages.py. Re-deriving
            # per-row instead of re-running _categorize() on the category column
            # alone is what fixes rows like an electric or internet bill
            # showing up under the wrong bucket.
            claimed = RecurringDetector(self.db).claimed_transaction_ids()
            df = self.db.df("""
                SELECT t.id, t.date, t.name, t.merchant_name,
                       COALESCE(t.user_category, t.category_primary, 'Other') AS category,
                       t.amount
                FROM silver.transactions t
                WHERE NOT t.is_income AND NOT t.is_transfer AND NOT t.pending
                  AND DATE_TRUNC('month', t.date)::DATE = DATE_TRUNC('month', CURRENT_DATE)::DATE
            """)

            def _bucket(r):
                if r["id"] in claimed:
                    disp = r["merchant_name"] if pd.notna(r["merchant_name"]) else normalize_merchant(r["name"]).title()
                else:
                    disp = r["category"]
                return _categorize(disp)

            df = df[df.apply(_bucket, axis=1) == label]
        elif label == "Earner 1 recurring income":
            df = self.db.df("""
                SELECT t.date, t.name, t.merchant_name,
                       COALESCE(t.user_category, t.category_primary, 'Other') AS category,
                       t.amount
                FROM silver.transactions t
                WHERE t.is_income AND NOT t.is_transfer AND NOT t.is_one_time
                  AND DATE_TRUNC('month', t.date)::DATE = DATE_TRUNC('month', CURRENT_DATE)::DATE
            """)
        else:
            df = pd.DataFrame(columns=["date", "name", "merchant_name", "category", "amount"])

        self._segment_table.setRowCount(0)
        if df.empty:
            self._segment_header.setText(
                f"{label} — no matching real transactions (manual/planned line item)."
            )
            return

        self._segment_header.setText(f"{label} — {len(df)} transaction(s)")
        for _, r in df.sort_values("date", ascending=False).iterrows():
            merchant = r["merchant_name"]
            if pd.isna(merchant):
                merchant = r["name"]
            i = self._segment_table.rowCount()
            self._segment_table.insertRow(i)
            for c, val in enumerate([str(r["date"]), merchant, r["category"], f"${r['amount']:,.2f}"]):
                self._segment_table.setItem(i, c, QTableWidgetItem(str(val)))

    def _add_manual_row(self, row):
        item_id = int(row["id"])
        notes = row["notes"] if pd.notna(row["notes"]) else None
        self._layout.addWidget(_RowWidget(
            row["label"], f"${row['monthly_amount']:,.2f}",
            bool(row["is_estimate"]), notes,
            on_edit=lambda _, r=row: self._edit(r),
            on_delete=lambda _, i=item_id: self._delete(i),
        ))

    def _total_row(self, label: str, amount: float) -> QLabel:
        lbl = QLabel(f"<b>{label}: ${amount:,.2f}</b>")
        lbl.setStyleSheet("padding: 6px 0;")
        return lbl

    def _add_new(self, section: str):
        dlg = _ItemDialog(parent=self)
        if dlg.exec():
            label, amount, is_estimate, notes = dlg.values()
            if label:
                add_cash_flow_item(self.db, section, label, amount, is_estimate, notes)
                self.refresh()

    def _edit(self, row):
        notes = row["notes"] if pd.notna(row["notes"]) else None
        dlg = _ItemDialog(row["label"], row["monthly_amount"], bool(row["is_estimate"]),
                           notes, parent=self)
        if dlg.exec():
            label, amount, is_estimate, notes = dlg.values()
            if label:
                update_cash_flow_item(self.db, int(row["id"]), label, amount, is_estimate, notes)
                self.refresh()

    def _delete(self, item_id: int):
        delete_cash_flow_item(self.db, item_id)
        self.refresh()

    def _dismiss(self, merchant: str, amount: float):
        dismiss_merchant(self.db, merchant, amount)
        self.refresh()

    def _summarize(self):
        self._btn_summarize.setEnabled(False)
        self._btn_summarize.setText("🤖 Thinking…")
        self._ai_summary_label.setText("Generating summary locally (Ollama)…")
        self._ai_summary_label.show()
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        try:
            text = summarize_cash_flow(
                self._last_total_in, self._last_total_out, self._last_category_totals
            )
            self._ai_summary_label.setText(f"🤖 {text}")
        except OllamaUnavailable as e:
            self._ai_summary_label.setText(f"⚠️ {e}")
        finally:
            self._btn_summarize.setEnabled(True)
            self._btn_summarize.setText("🤖 Summarize")
