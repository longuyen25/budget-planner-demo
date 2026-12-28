"""
Bills tab — shows every recurring charge expected this month, bucketed by which
paycheck has to cover it. Answers "how much cash do I need on hand before my next
payday so nothing bounces?"
"""
from datetime import date, timedelta

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame,
    QTableWidget, QTableWidgetItem, QHeaderView, QSpinBox, QDateEdit,
    QSizePolicy,
)
from PyQt6.QtCore import Qt, QDate
from PyQt6.QtGui import QColor, QFont

from app.database.connection import Database
from app.analysis.bill_calendar import (
    get_pay_schedule, save_pay_schedule, get_extended_paydays,
    get_bill_occurrences, bucket_by_payday, get_fixed_paydays_in_range,
    get_paydays_in_range,
)


def _prev_month(d: date) -> date:
    return date(d.year - 1, 12, 1) if d.month == 1 else date(d.year, d.month - 1, 1)


def _next_month(d: date) -> date:
    return date(d.year + 1, 1, 1) if d.month == 12 else date(d.year, d.month + 1, 1)


def _month_end(d: date) -> date:
    nxt = _next_month(d)
    return nxt - timedelta(days=1)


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
        item.setForeground(QColor(fg if fg else "#111111"))
    elif fg:
        item.setForeground(QColor(fg))
    return item


class BillCalendarTab(QWidget):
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

        # ── Month nav ────────────────────────────────────────────────────────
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
        self._month_lbl.setMinimumWidth(160)
        self._month_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next_btn = QPushButton("▶")
        self._next_btn.setFixedWidth(28)
        self._next_btn.setStyleSheet("padding: 6px 0;")
        self._next_btn.clicked.connect(self._go_next)
        header.addWidget(self._prev_btn)
        header.addWidget(self._month_lbl)
        header.addWidget(self._next_btn)
        header.addSpacing(24)

        self._kpi_needed = self._make_kpi("Still Needed This Month", "—")
        self._kpi_total = self._make_kpi("Total Bills This Month", "—")
        self._kpi_on_hand = self._make_kpi("On Hand (Checking)", "—")
        header.addWidget(self._kpi_needed)
        header.addWidget(self._kpi_total)
        header.addWidget(self._kpi_on_hand)
        header.addStretch()
        outer.addLayout(header)

        payday_row = QHBoxLayout()
        self._kpi_next_payday = self._make_kpi("Before Next Paycheck", "—")
        self._kpi_following_payday = self._make_kpi("Before Following Paycheck", "—")
        payday_row.addWidget(self._kpi_next_payday)
        payday_row.addWidget(self._kpi_following_payday)
        payday_row.addStretch()
        outer.addLayout(payday_row)

        # ── Pay schedule settings ───────────────────────────────────────────────
        sched_row = QHBoxLayout()
        sched_row.addWidget(QLabel("<b>Pay schedule</b>  —  Earner 1, day of month:"))
        self._fixed_day1 = QSpinBox()
        self._fixed_day1.setRange(1, 31)
        sched_row.addWidget(self._fixed_day1)
        sched_row.addWidget(QLabel("and"))
        self._fixed_day2 = QSpinBox()
        self._fixed_day2.setRange(1, 31)
        sched_row.addWidget(self._fixed_day2)
        sched_row.addSpacing(16)
        sched_row.addWidget(QLabel("Earner 2, a known payday (biweekly from there):"))
        self._biweekly_anchor = QDateEdit()
        self._biweekly_anchor.setCalendarPopup(True)
        sched_row.addWidget(self._biweekly_anchor)
        save_btn = QPushButton("Save schedule")
        save_btn.clicked.connect(self._save_schedule)
        sched_row.addWidget(save_btn)
        sched_row.addStretch()
        outer.addLayout(sched_row)

        hint = QLabel("Each row below is the stretch between paydays — the total is what needs to "
                       "already be in the account before that period's charges hit.")
        hint.setStyleSheet("color: #6e6e73; font-size: 10px;")
        outer.addWidget(hint)

        # ── Bill table ───────────────────────────────────────────────────────
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Date", "Bill", "Category", "Amount"])
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for i in (0, 2, 3):
            self._table.horizontalHeader().setSectionResizeMode(
                i, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        outer.addWidget(self._table, stretch=1)

    def _make_kpi(self, title: str, value: str) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame.setStyleSheet("""
            QFrame {
                background: rgba(255, 255, 255, 150);
                border: 1px solid rgba(255, 255, 255, 200);
                border-radius: 12px;
            }
        """)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(1)
        t = QLabel(title)
        t.setObjectName("kpi_title")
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
            lbl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {color}; border: none; background: transparent;")

    # ── Navigation ───────────────────────────────────────────────────────────

    def _go_prev(self):
        self._month = _prev_month(self._month)
        self.refresh()

    def _go_next(self):
        self._month = _next_month(self._month)
        self.refresh()

    def _save_schedule(self):
        fixed_days = [self._fixed_day1.value(), self._fixed_day2.value()]
        anchor = self._biweekly_anchor.date().toPyDate()
        save_pay_schedule(self.db, fixed_days, anchor)
        self.refresh()

    # ── Refresh ──────────────────────────────────────────────────────────────

    def refresh(self):
        self._month_lbl.setText(self._month.strftime("%B %Y"))

        schedule = get_pay_schedule(self.db)
        self._fixed_day1.blockSignals(True)
        self._fixed_day2.blockSignals(True)
        self._biweekly_anchor.blockSignals(True)
        days = schedule["fixed_paydays"]
        self._fixed_day1.setValue(days[0] if len(days) > 0 else 1)
        self._fixed_day2.setValue(days[1] if len(days) > 1 else 15)
        self._biweekly_anchor.setDate(QDate(schedule["biweekly_anchor"].year,
                                           schedule["biweekly_anchor"].month,
                                           schedule["biweekly_anchor"].day))
        self._fixed_day1.blockSignals(False)
        self._fixed_day2.blockSignals(False)
        self._biweekly_anchor.blockSignals(False)

        today = date.today()

        # If the whole displayed window has already elapsed (e.g. the tab was
        # left open — or just not opened — across a month boundary), jump
        # forward to the current month so "still needed" is never stale.
        if _month_end(self._month) < today:
            self._month = date(today.year, today.month, 1)
            self._month_lbl.setText(self._month.strftime("%B %Y"))

        month_start = self._month
        month_end = _month_end(self._month)

        try:
            paydays = get_extended_paydays(schedule, month_start, month_end, today=today)
            view_end = paydays[-1][0] if paydays else month_end
            occurrences = get_bill_occurrences(self.db, month_start, view_end, today=today)
            periods = bucket_by_payday(occurrences, paydays, month_start, view_end)
        except Exception as e:
            import traceback
            self._table.setRowCount(1)
            self._table.setColumnCount(1)
            self._table.setHorizontalHeaderLabels(["Error"])
            self._table.setItem(0, 0, _cell(f"Error loading bill calendar: {e}", fg="#c62828"))
            traceback.print_exc()
            return
        self._table.setColumnCount(4)
        self._table.setHorizontalHeaderLabels(["Date", "Bill", "Category", "Amount"])

        # "Total Bills This Month" and "Still Needed This Month" are both scoped
        # to the calendar month only (Jul 1-31), even though the view/table below
        # extends further to close out the pay cycle - otherwise a bill landing
        # just past month-end (like an August payment due before the next payday)
        # would look like it was still owed "this month". The "Before Next/
        # Following Paycheck" boxes below are what cover spend past month-end.
        total_period = sum(o.amount for o in occurrences if o.date <= month_end)
        still_needed = sum(o.amount for o in occurrences if today <= o.date <= month_end)

        # The two paycheck-cycle boxes below can need bills further out than
        # the main table's view_end (e.g. through the 15th when the table only
        # extends to the 1st). Extend the table itself to match that same
        # range - otherwise the boxes show totals for periods the table below
        # never actually breaks down, which reads as bills going missing.
        fixed_paydays = get_fixed_paydays_in_range(schedule, today, today + timedelta(days=95))
        upcoming_fixed = [d for d in fixed_paydays if d > today]
        box_end = upcoming_fixed[2] if len(upcoming_fixed) >= 3 else (
            upcoming_fixed[-1] if upcoming_fixed else view_end)
        if box_end > view_end:
            box_occurrences = get_bill_occurrences(self.db, month_start, box_end, today=today)
            view_end = box_end
            occurrences = box_occurrences
            paydays = get_paydays_in_range(schedule, month_start, view_end)
            periods = bucket_by_payday(occurrences, paydays, month_start, view_end)
        else:
            box_occurrences = occurrences

        if view_end > month_end:
            self._month_lbl.setText(
                f"{self._month.strftime('%B %Y')}  (covers through {view_end.strftime('%b %d')})")
        else:
            self._month_lbl.setText(self._month.strftime("%B %Y"))

        on_hand_row = self.db.fetchone("""
            SELECT COALESCE(SUM(current_balance), 0) FROM silver.accounts
            WHERE type = 'depository' AND subtype = 'checking'
        """)
        on_hand = on_hand_row[0] if on_hand_row and on_hand_row[0] is not None else 0.0

        self._set_kpi(self._kpi_total, f"${total_period:,.2f}")
        self._set_kpi(self._kpi_on_hand, f"${on_hand:,.2f}")
        self._set_kpi(self._kpi_needed, f"${still_needed:,.2f}",
                      "#c62828" if still_needed > 0 else "#2e7d32")

        # Bills within each full Earner-1 paycheck-to-paycheck stretch, anchored on
        # whichever cycle we're currently in — not "from today", the whole
        # period. Rolls forward automatically as today crosses each payday:
        # box 1 is always (next Earner 1 payday -> the one after), box 2 is the
        # stretch after that.
        if len(upcoming_fixed) >= 2:
            p1_start, p1_end = upcoming_fixed[0], upcoming_fixed[1]
            p1_total = sum(o.amount for o in box_occurrences if p1_start < o.date <= p1_end)
            label1 = f"{p1_start.strftime('%b %d')} → {p1_end.strftime('%b %d')}"
            self._set_kpi(self._kpi_next_payday, f"${p1_total:,.2f}",
                          "#c62828" if p1_total > 0 else "#2e7d32")
            self._kpi_next_payday.findChild(QLabel, "kpi_title").setText(label1)
        else:
            self._set_kpi(self._kpi_next_payday, "—")

        if len(upcoming_fixed) >= 3:
            p2_start, p2_end = upcoming_fixed[1], upcoming_fixed[2]
            p2_total = sum(o.amount for o in box_occurrences if p2_start < o.date <= p2_end)
            label2 = f"{p2_start.strftime('%b %d')} → {p2_end.strftime('%b %d')}"
            self._set_kpi(self._kpi_following_payday, f"${p2_total:,.2f}",
                          "#c62828" if p2_total > 0 else "#2e7d32")
            self._kpi_following_payday.findChild(QLabel, "kpi_title").setText(label2)
        else:
            self._set_kpi(self._kpi_following_payday, "—")

        PERIOD_BG = QColor(240, 240, 240)
        PAST_FG = "#6e6e73"

        self._table.setRowCount(0)
        for period in periods:
            r = self._table.rowCount()
            self._table.insertRow(r)
            start_label = period.start.strftime("%b %d") if period.start else month_start.strftime("%b %d")
            end_label = period.end.strftime("%b %d")
            earner_label = f" — {period.earner} payday" if period.earner else " — no payday left this month"
            is_past_period = period.end < today
            label = f"{start_label} → {end_label}{earner_label}"
            if is_past_period:
                label += "  (past)"
            self._table.setItem(r, 0, _cell("", bg=PERIOD_BG))
            name_item = _cell(label, bold=True, bg=PERIOD_BG)
            self._table.setItem(r, 1, name_item)
            self._table.setItem(r, 2, _cell("", bg=PERIOD_BG))
            self._table.setItem(r, 3, _cell(f"${period.total:,.2f}", align_right=True,
                                             bold=True, bg=PERIOD_BG))

            for bill in period.bills:
                r = self._table.rowCount()
                self._table.insertRow(r)
                is_past = bill.date < today
                fg = PAST_FG if is_past else None
                freq_tag = " (weekly)" if bill.frequency == "weekly" else ""
                self._table.setItem(r, 0, _cell(bill.date.strftime("%b %d"), fg=fg))
                self._table.setItem(r, 1, _cell(f"    {bill.merchant}{freq_tag}", fg=fg))
                self._table.setItem(r, 2, _cell(bill.category, fg=fg))
                self._table.setItem(r, 3, _cell(f"${bill.amount:,.2f}", align_right=True, fg=fg))
