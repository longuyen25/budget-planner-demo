# Analysis Engine

## Overview

The analysis engine is split into three modules, each backed by DuckDB SQL queries that return pandas DataFrames directly via `.df()`.

| Module | File | Purpose |
|--------|------|---------|
| Monthly summaries | `app/analysis/monthly_summary.py` | Income vs expense totals, recent transactions |
| Budget tracking | `app/analysis/budget_tracker.py` | Actual vs budgeted, health score, suggestions |
| Trend analysis | `app/analysis/trends.py` | Rolling averages, YoY, net worth, merchants |

---

## MonthlySummaryEngine

```python
engine = MonthlySummaryEngine(db)
```

### `get_monthly_totals(months=12) -> DataFrame`

Returns a row per month for the trailing N months.

```sql
SELECT DATE_TRUNC('month', date)                                        AS month,
       SUM(amount) FILTER (WHERE is_income)                             AS income,
       SUM(amount) FILTER (WHERE NOT is_income AND NOT is_transfer)     AS expenses,
       SUM(amount) FILTER (WHERE is_income)
         - SUM(amount) FILTER (WHERE NOT is_income AND NOT is_transfer) AS net
FROM transactions
WHERE date >= CURRENT_DATE - INTERVAL (? - 1) MONTH
  AND NOT pending
GROUP BY 1
ORDER BY 1
```

**Example output:**

| month | income | expenses | net |
|-------|--------|----------|-----|
| 2025-04-01 | 6,044.51 | 3,201.18 | 2,843.33 |
| 2025-05-01 | 6,044.51 | 4,102.67 | 1,941.84 |
| … | … | … | … |

### `get_current_month_summary() -> dict`

Returns a dict with keys `income`, `expenses`, `net`, `largest_expense_category`.

### `get_recent_transactions(limit=10) -> DataFrame`

Most recent non-pending transactions with account name, merchant, category, and amount — used by the Dashboard's recent-transactions table.

---

## BudgetTracker

```python
tracker = BudgetTracker(db)
```

### `get_budget_vs_actual(month: date) -> DataFrame`

LEFT JOINs the `budgets` table with actual spending from `transactions`.

```sql
SELECT b.name,
       b.category,
       b.amount                                                          AS budgeted,
       COALESCE(SUM(t.amount), 0)                                       AS actual,
       b.amount - COALESCE(SUM(t.amount), 0)                            AS remaining,
       ROUND(COALESCE(SUM(t.amount), 0) / NULLIF(b.amount, 0) * 100, 1) AS pct_used
FROM budgets b
LEFT JOIN transactions t
       ON COALESCE(t.user_category, t.category_primary, 'Other') = b.category
      AND DATE_TRUNC('month', t.date) = ?
      AND NOT t.is_income
      AND NOT t.is_transfer
      AND NOT t.pending
WHERE b.month = ?
GROUP BY b.id, b.name, b.category, b.amount
ORDER BY pct_used DESC
```

**Example output:**

| name | category | budgeted | actual | remaining | pct_used |
|------|----------|----------|--------|-----------|---------|
| Dining | FOOD_AND_DRINK | 600 | 723.45 | -123.45 | 120.6 |
| Groceries | GENERAL_MERCHANDISE | 500 | 412.10 | 87.90 | 82.4 |
| … | … | … | … | … | … |

### `get_overall_budget_health(month) -> float`

Returns the ratio of total actual spending to total budgeted. Values below 1.0 indicate under-budget overall.

### `get_over_budget_categories(month) -> list[str]`

Category names where `actual > budgeted`.

### `suggest_budgets(target_month) -> DataFrame`

Computes the 3-month rolling average per category (excluding the target month) and returns it as a suggested budget. Used by the Budgets tab's "Copy From Last Month" flow and the ML insights panel.

```sql
SELECT COALESCE(user_category, category_primary, 'Other') AS category,
       AVG(monthly_total)                                  AS suggested_amount
FROM (
    SELECT DATE_TRUNC('month', date)                            AS month,
           COALESCE(user_category, category_primary, 'Other')  AS category,
           SUM(amount)                                          AS monthly_total
    FROM transactions
    WHERE NOT is_income AND NOT is_transfer AND NOT pending
      AND date < DATE_TRUNC('month', ?)
    GROUP BY 1, 2
)
WHERE month >= DATE_TRUNC('month', ?) - INTERVAL 3 MONTH
GROUP BY category
ORDER BY suggested_amount DESC
```

---

## TrendEngine

```python
engine = TrendEngine(db)
```

### `rolling_average(category, window_months=3) -> Series`

Uses a DuckDB window function so the rolling average is computed in a single query.

```sql
SELECT month,
       AVG(monthly_total) OVER (
           ORDER BY month
           ROWS BETWEEN ? PRECEDING AND CURRENT ROW
       ) AS rolling_avg
FROM (
    SELECT DATE_TRUNC('month', date)  AS month,
           SUM(amount)                AS monthly_total
    FROM transactions
    WHERE COALESCE(user_category, category_primary, 'Other') = ?
      AND NOT is_income AND NOT is_transfer
    GROUP BY 1
)
ORDER BY month
```

### `yoy_comparison(category) -> DataFrame`

Compares each month to the same month a year ago using `LAG(12)`.

```sql
SELECT month,
       monthly_total,
       LAG(monthly_total, 12) OVER (ORDER BY month) AS prior_year,
       monthly_total - LAG(monthly_total, 12) OVER (ORDER BY month) AS yoy_delta
FROM (monthly totals subquery)
```

### `top_merchants(month, n=10) -> DataFrame`

Aggregates spending by `COALESCE(merchant_name, name)` for the selected month.

### `net_worth_over_time() -> DataFrame`

Reads from `balance_snapshots` — credit account balances are stored as positive and subtracted:

```sql
SELECT date,
       SUM(CASE WHEN a.type = 'credit' THEN -bs.balance ELSE bs.balance END) AS net_worth
FROM balance_snapshots bs
JOIN accounts a ON a.id = bs.account_id
GROUP BY date
ORDER BY date
```

### `spending_by_category(month) -> DataFrame`

Pie-chart data: top categories by total spend for the given month, with everything below the top 5 collapsed into "Other".

---

## Category Resolution

All analysis queries use the same expression to respect user overrides:

```sql
COALESCE(user_category, category_primary, 'Other')
```

User overrides set in the Transactions tab's right-click menu always win over the parser's automatic categorization.
