from datetime import date

import pandas as pd
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame, QLabel,
    QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QPushButton
)
from PyQt6.QtCore import Qt

from app.database.connection import Database
from app.analysis.monthly_summary import MonthlySummaryEngine
from app.analysis.budget_tracker import BudgetTracker
from app.analysis.recurring import RecurringDetector
from app.analysis.forecaster import Forecaster
from app.analysis.spending_insights import SpendingInsightsEngine
from app.ui.widgets.chart_canvas import ChartCanvas


def _kpi_card(title: str, value: str, color: str = "#1565c0") -> QFrame:
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    frame.setStyleSheet(f"""
        QFrame {{
            background: rgba(255, 255, 255, 150);
            border: 1px solid rgba(255, 255, 255, 200);
            border-top: 3px solid {color};
            border-radius: 14px;
        }}
    """)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 10, 14, 12)
    lbl_title = QLabel(title)
    lbl_title.setStyleSheet("color: #6e6e73; font-size: 11px; font-weight: 500; border: none; background: transparent;")
    lbl_value = QLabel(value)
    lbl_value.setStyleSheet(f"color: {color}; font-size: 15px; font-weight: 700; border: none; background: transparent;")
    layout.addWidget(lbl_title)
    layout.addWidget(lbl_value)
    return frame


def _goal_text(goal: dict) -> str:
    """Short enough for a card: what is saved out of the target, in thousands."""
    if goal["target"] <= 0:
        return "Not set"
    return f"${goal['current'] / 1000:,.1f}k of ${goal['target'] / 1000:,.1f}k"


class DashboardTab(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._summary = MonthlySummaryEngine(db)
        self._tracker = BudgetTracker(db)
        self._recurring = RecurringDetector(db)
        self._forecaster = Forecaster(db)
        self._insights_engine = SpendingInsightsEngine(db)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        outer = QVBoxLayout(self)

        # Promo deadline alert banner (hidden until promos found)
        self._promo_frame = QFrame()
        self._promo_frame.setVisible(False)
        banner_row = QHBoxLayout(self._promo_frame)
        banner_row.setContentsMargins(0, 0, 0, 0)
        self._promo_banner = QLabel("")
        self._promo_banner.setWordWrap(True)
        self._promo_banner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        dismiss_btn = QPushButton("✕")
        dismiss_btn.setFixedSize(24, 24)
        dismiss_btn.setFlat(True)
        dismiss_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; font-size: 14px; color: #555; } "
            "QPushButton:hover { color: #000; }"
        )
        dismiss_btn.clicked.connect(lambda: self._promo_frame.setVisible(False))
        banner_row.addWidget(self._promo_banner)
        banner_row.addWidget(dismiss_btn)
        outer.addWidget(self._promo_frame)

        # KPI row
        self._kpi_row = QHBoxLayout()
        outer.addLayout(self._kpi_row)

        # Charts row
        charts_row = QHBoxLayout()
        self._bar_canvas = ChartCanvas(height=3)
        self._donut_canvas = ChartCanvas(height=3)
        charts_row.addWidget(self._bar_canvas)
        charts_row.addWidget(self._donut_canvas)
        outer.addLayout(charts_row)

        # Bottom: recent transactions + insights
        bottom = QHBoxLayout()

        # Recent transactions
        txn_panel = QVBoxLayout()
        txn_panel.addWidget(QLabel("<b>Recent Transactions</b>"))
        self._txn_table = QTableWidget(0, 4)
        self._txn_table.setHorizontalHeaderLabels(["Date", "Merchant", "Category", "Amount"])
        self._txn_table.horizontalHeader().setStretchLastSection(True)
        self._txn_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._txn_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        txn_panel.addWidget(self._txn_table)
        bottom.addLayout(txn_panel, stretch=3)

        # Insights panel
        insights_outer = QVBoxLayout()
        insights_outer.addWidget(QLabel("<b>Insights</b>"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(320)
        self._insights_widget = QWidget()
        self._insights_layout = QVBoxLayout(self._insights_widget)
        self._insights_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self._insights_widget)
        insights_outer.addWidget(scroll)
        bottom.addLayout(insights_outer, stretch=2)

        outer.addLayout(bottom)

    def refresh(self):
        summary = self._summary.get_current_month_summary()

        # Clear and rebuild KPI cards
        while self._kpi_row.count():
            item = self._kpi_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self._kpi_row.addWidget(_kpi_card("Recognized Income", f"${summary['income']:,.2f}", "#2e7d32"))
        self._kpi_row.addWidget(_kpi_card("Pending Income", f"${summary['pending_income']:,.2f}", "#b45309"))
        self._kpi_row.addWidget(_kpi_card("Total Income", f"${summary['total_income']:,.2f}", "#1565c0"))
        self._kpi_row.addWidget(_kpi_card("Expenses", f"${summary['expenses']:,.2f}", "#c62828"))
        net = summary["total_income"] - summary["expenses"]
        net_color = "#2e7d32" if net >= 0 else "#c62828"
        self._kpi_row.addWidget(_kpi_card("Net", f"{'-' if net < 0 else '+'}${abs(net):,.2f}", net_color))

        ef = self._summary.get_emergency_fund_status()
        ef_color = "#2e7d32" if ef["pct"] >= 100 else "#b45309" if ef["pct"] >= 34 else "#c62828"
        self._kpi_row.addWidget(_kpi_card(
            "Emergency (3 mo)",
            _goal_text(ef),
            ef_color))

        sf = self._summary.get_savings_goal_status()
        sf_color = "#2e7d32" if sf["pct"] >= 100 else "#b45309" if sf["pct"] >= 34 else "#c62828"
        self._kpi_row.addWidget(_kpi_card(
            "Savings Goal",
            _goal_text(sf),
            sf_color))

        try:
            self._refresh_promo_banner()
        except Exception:
            pass
        self._draw_bar_chart()
        self._draw_donut_chart()
        self._load_recent_transactions()
        self._load_insights()

    def _refresh_promo_banner(self):
        promos = self._insights_engine.get_urgent_promos(60)
        if promos.empty:
            self._promo_frame.setVisible(False)
            return
        deferred = promos[promos["is_deferred_interest"] == True]
        if deferred.empty:
            self._promo_frame.setVisible(False)
            return

        top = deferred.iloc[0]
        days = int(top["days_remaining"])
        bal = float(top["promo_balance"])
        account = top["account"]

        if days <= 30:
            months_left = max(int(top["months_remaining"]) if top["months_remaining"] and top["months_remaining"] > 0 else 1, 1)
            monthly = round(bal / months_left, 2)
            msg = (f"⚠  URGENT — Deferred interest on {account}: ${bal:,.2f} expires in {days} days. "
                   f"Pay ${monthly:,.2f}/mo or face back-interest charges on the full original balance.")
            style = ("background: rgba(255, 235, 238, 210); color: #b71c1c; "
                     "border: 1px solid rgba(255, 255, 255, 190); border-left: 5px solid #c62828; "
                     "border-radius: 14px; padding: 10px 14px; font-size: 12px; font-weight: bold;")
        else:
            months_left = max(int(top["months_remaining"]) if top["months_remaining"] and top["months_remaining"] > 0 else 1, 1)
            monthly = round(bal / months_left, 2)
            msg = (f"⚠  Deferred interest promo on {account}: ${bal:,.2f} expires in {days} days. "
                   f"Pay ${monthly:,.2f}/mo to clear it in time.")
            style = ("background: rgba(255, 243, 224, 210); color: #e65100; "
                     "border: 1px solid rgba(255, 255, 255, 190); border-left: 5px solid #f57c00; "
                     "border-radius: 14px; padding: 10px 14px; font-size: 12px;")

        extra = len(deferred) - 1
        if extra > 0:
            msg += f"  (+{extra} more promo deadline{'s' if extra > 1 else ''} — see Spending Insights tab)"

        self._promo_banner.setText(msg)
        self._promo_banner.setStyleSheet(style)
        self._promo_frame.setStyleSheet(f"QFrame {{ {style} }}")
        self._promo_frame.setVisible(True)

    def _draw_bar_chart(self):
        df = self._summary.get_monthly_totals(6)
        ax = self._bar_canvas.axes
        ax.clear()
        if df.empty:
            ax.text(0.5, 0.5, "No data", ha="center", transform=ax.transAxes)
        else:
            pending_df = self._summary.get_monthly_pending_income(6)
            pending_by_month = dict(zip(pending_df["month"], pending_df["pending_income"]))
            pending = df["month"].map(lambda m: pending_by_month.get(m, 0.0)).fillna(0)

            x = range(len(df))
            labels = df["month"].astype(str).str[:7].tolist()
            income = df["income"].fillna(0)
            expenses = df["expenses"].fillna(0)
            w = 0.35
            ax.bar([i - w/2 for i in x], income, width=w, label="Income", color="#2e7d32", alpha=0.8)
            if pending.sum() > 0:
                ax.bar([i - w/2 for i in x], pending, width=w, bottom=income,
                       label="Pending Income", color="#f57c00", alpha=0.9)
            ax.bar([i + w/2 for i in x], expenses, width=w, label="Expenses", color="#c62828", alpha=0.8)
            ax.set_xticks(list(x))
            ax.set_xticklabels(labels, rotation=30, ha="right", fontsize=8)
            ax.set_title("Income vs Expenses (6 months)", fontsize=10)
            ax.set_ylim(top=ax.get_ylim()[1] * 1.18)  # headroom so the legend never covers a bar
            ax.legend(fontsize=8, loc="upper right", ncol=2)
        self._bar_canvas.draw()

    def _draw_donut_chart(self):
        from app.analysis.trends import TrendEngine
        df = TrendEngine(self.db).spending_by_category(date.today())
        ax = self._donut_canvas.axes
        ax.clear()
        if df.empty:
            ax.text(0.5, 0.5, "No data", ha="center", transform=ax.transAxes)
        else:
            top = df.head(5)
            others = df.iloc[5:]["total"].sum()
            labels = top["category"].tolist()
            values = top["total"].tolist()
            if others > 0:
                labels.append("Other")
                values.append(others)
            ax.pie(values, labels=labels, autopct="%1.0f%%", startangle=90,
                   wedgeprops={"width": 0.5}, textprops={"fontsize": 8})
            ax.set_title("Spending by Category", fontsize=10)
        self._donut_canvas.draw()

    def _load_recent_transactions(self):
        df = self._summary.get_recent_transactions(10)
        self._txn_table.setRowCount(0)
        if df.empty:
            return
        for _, row in df.iterrows():
            r = self._txn_table.rowCount()
            self._txn_table.insertRow(r)
            merchant = row.get("merchant_name")
            if pd.isna(merchant):
                merchant = row.get("name", "")
            category = row.get("category")
            category = "—" if pd.isna(category) else category
            amt = f"{'+'if row.get('is_income') else '-'}${row['amount']:,.2f}"
            for c, val in enumerate([str(row["date"])[:10], merchant, category, amt]):
                self._txn_table.setItem(r, c, QTableWidgetItem(str(val)))

    def _load_insights(self):
        for i in reversed(range(self._insights_layout.count())):
            w = self._insights_layout.itemAt(i).widget()
            if w:
                w.deleteLater()

        # Category spending trends (non-luxury/discretionary)
        _LUXURY = {"Dining", "Entertainment", "Shopping", "Personal Care"}
        from app.analysis.trends import TrendEngine
        trends = TrendEngine(self.db).category_trends()
        has_trends = False
        if not trends.empty:
            luxury = trends[trends["category"].isin(_LUXURY)].head(5)
            if not luxury.empty:
                has_trends = True
                self._insights_layout.addWidget(QLabel("<b>📊 Discretionary Trends (vs last month)</b>"))
                for _, row in luxury.iterrows():
                    up = row["direction"] == "up"
                    arrow = "↑" if up else "↓"
                    color = "#c62828" if up else "#2e7d32"
                    pct = abs(row["pct_change"])
                    delta = abs(row["delta"])
                    lbl = QLabel(
                        f'<span style="color:{color}"><b>{arrow}</b></span>'
                        f' {row["category"]}: '
                        f'<span style="color:{color}">${delta:,.0f} ({pct:.0f}%)</span>'
                    )
                    lbl.setWordWrap(True)
                    self._insights_layout.addWidget(lbl)

        # Recurring
        recurring = [r for r in self._recurring.detect_recurring() if r.confidence >= 0.7]
        if recurring:
            self._insights_layout.addWidget(QLabel(f"<b>🔄 {len(recurring)} recurring charge(s) detected</b>"))
            for r in recurring[:3]:
                lbl = QLabel(f"• {r.merchant} ${r.amount:.2f}/{r.frequency} — next {r.next_expected_date}")
                lbl.setWordWrap(True)
                self._insights_layout.addWidget(lbl)

        # Forecasts for over-budget categories
        over = self._tracker.get_over_budget_categories(date.today())
        if over:
            self._insights_layout.addWidget(QLabel("<b>📈 Over-budget forecasts</b>"))
            forecasts = self._forecaster.get_all_forecasts()
            fc_map = dict(zip(forecasts["category"], forecasts["eom_forecast"]))
            for cat in over[:3]:
                fc = fc_map.get(cat)
                if fc:
                    lbl = QLabel(f"• {cat}: projected ${fc:,.2f} by month end")
                    lbl.setWordWrap(True)
                    self._insights_layout.addWidget(lbl)

        if not has_trends and not recurring and not over:
            self._insights_layout.addWidget(QLabel("No insights yet — sync more data to unlock analysis."))
