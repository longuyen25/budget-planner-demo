# UI Guide

## Application Layout

```
┌─────────────────────────────────────────────────────────────┐
│  File   Help                                  [menu bar]    │
├─────────────────────────────────────────────────────────────┤
│  Dashboard │ Accounts │ Transactions │ Budgets │ Reports    │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│                    [active tab content]                     │
│                                                             │
├─────────────────────────────────────────────────────────────┤
│  Last synced: 2 minutes ago          ● Ready                │
└─────────────────────────────────────────────────────────────┘
```

**Demo mode** adds a yellow banner below the tab bar:  
`⚠ Demo Mode — no real financial data`

---

## Menu Bar

### File
| Item | Shortcut | Action |
|------|----------|--------|
| Rescan Statements | Ctrl+R | Rescans `~/Documents/bank_statements/` immediately |
| Export CSV… | | Saves current Transactions view to CSV |
| Backup Database… | | Opens save dialog; copies budget.duckdb to chosen location |
| Quit | Ctrl+Q | Closes app |

### Help
| Item | Action |
|------|--------|
| About | Shows version, Python version, DuckDB version |

---

## Dashboard Tab

### KPI Cards (top row)

Four cards showing current-month figures:
- **Income** — total income this month (green)
- **Expenses** — total non-transfer expenses (red)
- **Net** — income minus expenses (green if positive, red if negative)
- **Budget Used** — percentage of total budgeted amount spent

### Charts (middle row)

**Bar chart — Income vs Expenses (last 6 months)**  
Side-by-side bars per month. Income in teal, expenses in coral.

**Donut chart — Spending by Category (this month)**  
Top 5 categories by spend, remainder collapsed into "Other". Clicking a slice opens the Transactions tab filtered to that category.

### Recent Transactions (lower left)

10-row read-only table: Date | Merchant | Category | Amount  
Clicking a row opens the Transactions tab with that transaction highlighted.

### Insights Panel (lower right)

Auto-generated cards, refreshed each time the tab is focused:

- **Anomalies** — each flagged transaction shows merchant, amount, expected range, and severity badge
- **Upcoming Bills** — recurring items due within 14 days with next expected date and amount
- **Over-budget Warnings** — categories where the end-of-month forecast exceeds the budget
- **Budget Suggestions** — recommended budget amounts based on 3-month averages

---

## Accounts Tab

```
[Import Statements…]  [Reprocess Account]  [Remove Selected]
─────────────────────────────────────────────
▼ Demo Bank
    Demo Checking           $4,200.00    depository/checking
    Demo Savings            $12,500.00   depository/savings
    Demo Visa               -$1,340.00   credit/credit card
    Demo Mastercard         -$3,820.00   credit/credit card
    ...
```

Institutions are collapsed/expanded with the disclosure triangle. Balance colors: positive = dark gray, credit card negative = red.

**Import Statements…** — opens the Import Dialog to manually select a statement file.

**Reprocess Account** — re-queues the selected account's imported files for re-processing on the next scan.

**Remove Selected** — hard-deletes the selected institution or account, including all transactions and balance history. Cannot be undone.

---

## Transactions Tab

### Filter Bar

```
[Apr 1, 2025] to [Apr 30, 2025]  [All Accounts ▼]  [All Categories ▼]  [Search…]
```

Filters are applied client-side via the proxy model — no DB query on each keystroke.

### Table

Columns: Date | Account | Merchant | Category | Amount | Pending

- Sorted by Date descending by default; click any column header to re-sort
- Amounts displayed in red for expenses, green for income
- Pending transactions shown in italic gray
- Category column shows the effective category (`user_category` if set, otherwise `category_primary`)

### Right-Click Menu

| Option | Action |
|--------|--------|
| Edit Category | Opens a combo box with all known categories; sets `user_category` |
| Mark as Transfer | Toggles `is_transfer` flag; excluded from expense totals |
| Mark as Income | Toggles `is_income` flag |
| Add / Edit Note | Opens text input dialog; saves to `notes` column |

---

## Budgets Tab

### Month Selector

`[< Apr 2025 >]`  — left/right arrows move month by month.

### Toolbar

- **+ Add Budget** — dialog with category picker (dropdown of known categories), name field, and amount field
- **Copy From Last Month** — duplicates all budget rows from the previous month (skips categories that already have a row this month)

### Budget Row

```
┌─────────────────────────────────────────────────────────┐
│ Dining Out       ████████████░░░░  $723 / $600    [✏] [✕]│
└─────────────────────────────────────────────────────────┘
```

- Progress bar turns orange above 80%, red above 100%
- Click ✏ to edit the budget amount inline
- Click ✕ to delete the budget row

---

## Reports Tab

### Report Selector (left panel)

1. Monthly Income & Expenses
2. Spending by Category
3. Budget vs Actual
4. Net Worth Over Time
5. Top Merchants

Selecting a report renders immediately in the chart area.

### Chart Area (right panel)

All charts rendered via matplotlib embedded in Qt (`FigureCanvasQTAgg`). Chart type per report:

| Report | Chart Type | Notes |
|--------|-----------|-------|
| Monthly I/E | Grouped bar | Last 12 months |
| Spending by Category | Pie | Selected month; top 8 categories |
| Budget vs Actual | Grouped bar | Selected month; pairs per category |
| Net Worth | Line | All time from first balance snapshot |
| Top Merchants | Horizontal bar | Selected month; top 10 |

### Export Buttons

- **Export PNG** — saves chart as high-DPI PNG via `fig.savefig(path, dpi=150)`
- **Export CSV** — saves the underlying DataFrame as CSV

---

## Status Bar

Bottom of the main window, always visible.

| State | Appearance |
|-------|-----------|
| Ready | `Last synced: 4 minutes ago  ● Ready` (gray dot) |
| Syncing | `Syncing… Chase (2/4)  ◌ Syncing` (animated spinner) |
| Error | `Sync failed: network timeout  ● Error` (red dot) |
| Demo mode | `Demo mode — data is synthetic  ● Ready` |
