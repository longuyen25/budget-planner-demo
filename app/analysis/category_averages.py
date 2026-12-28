"""
Running monthly averages for every discretionary spending category (not just a
hand-picked few), computed from real transactions and refreshed live. Sums ALL
matching transactions per category - including refunds, which net out
automatically since a matched refund/return is is_income=True and gets
subtracted rather than ignored.

Categories already claimed by RecurringDetector's per-merchant clustering
(shown under Fixed Bills) are excluded via exclude_ids, so the same real
dollars are never counted twice between the Fixed Bills and Discretionary
sections of the Cash Flow tab.
"""
from app.database.connection import Database
from app.analysis.recurring import AVERAGING_WINDOW_START


def compute_category_averages(db: Database, exclude_ids: frozenset = frozenset()) -> dict[str, dict]:
    df = db.df(f"""
        SELECT id, date, COALESCE(user_category, category_primary) AS category,
               amount, is_income
        FROM silver.transactions
        WHERE NOT is_transfer AND NOT pending
          AND date >= '{AVERAGING_WINDOW_START}'
          AND COALESCE(user_category, category_primary, 'Other') NOT IN ('Income', 'Transfer')
    """)
    if df.empty:
        return {}
    if exclude_ids:
        df = df[~df["id"].isin(exclude_ids)]
    if df.empty:
        return {}

    # An income row with no category at all isn't a refund of anything - it's
    # just an uncategorized deposit (HSA transfer, tax refund, reimbursement),
    # already counted in the Income KPI. Only net income rows against a real,
    # named category (a refund of an actual purchase); drop uncategorized
    # income instead of letting it collapse into a misleading negative "Other".
    df = df[~(df["is_income"] & df["category"].isna())]
    df["category"] = df["category"].fillna("Other")
    if df.empty:
        return {}

    months = df["date"].apply(lambda d: d.strftime("%Y-%m")).nunique() or 1

    results = {}
    for label, group in df.groupby("category"):
        net = (group.loc[~group["is_income"], "amount"].sum()
               - group.loc[group["is_income"], "amount"].sum())
        if net == 0:
            continue
        results[label] = {
            "total": round(net, 2),
            "avg": round(net / months, 2),
            "months": months,
            "count": len(group),
        }
    return results
