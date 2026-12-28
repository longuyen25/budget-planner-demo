# ML Engine

## Overview

Four ML/analytics components run on top of local transaction history. All degrade gracefully when there isn't enough data.

| Component | File | Min Data Required | Method |
|-----------|------|-------------------|--------|
| Forecaster | `app/analysis/forecaster.py` | ≥3 months per category | ARIMA(1,1,0) or rolling mean |
| AnomalyDetector | `app/analysis/anomaly.py` | ≥10 transactions per category | Z-score or IQR |
| RecurringDetector | `app/analysis/recurring.py` | ≥2 occurrences same merchant+amount | Interval clustering |
| Categorizer ML | `app/analysis/categorizer.py` | ≥50 user category overrides | TF-IDF + Logistic Regression |

---

## Forecaster

### End-of-month projection

For the current calendar month, the forecaster uses a simple linear day-rate:

```python
days_elapsed = (as_of - month_start).days + 1
days_in_month = (month_end - month_start).days + 1
forecast = (actual_so_far / days_elapsed) * days_in_month
```

This does not require historical data and is always available.

### Next-month forecast — ARIMA

When ≥ `MIN_MONTHS_FOR_FORECAST` (3) months of history exist for a category, the forecaster fits an ARIMA(1,1,0) model using `statsmodels`:

```python
from statsmodels.tsa.arima.model import ARIMA

model = ARIMA(history, order=(1, 1, 0))
result = model.fit()
forecast = result.forecast(steps=1)[0]
```

If fitting fails (insufficient variance, convergence error) or fewer than 3 months of history exist, the forecaster falls back to the 3-month rolling mean.

### `get_all_forecasts(as_of_date) -> DataFrame`

Returns one row per category with columns: `category`, `forecast`, `budget`, `variance` (forecast - budget). Categories without a budget entry show `NaN` in the budget column. Used by the Dashboard Insights panel to surface over-budget warnings.

---

## AnomalyDetector

Detects individual transactions that are unusually large relative to that category's historical distribution.

### Z-score method (n ≥ 30)

```python
mean = history.mean()
std  = history.std()
lower = mean - z * std   # z = 2.5
upper = mean + z * std
```

### IQR method (n < 30 but ≥ 10)

```python
q1, q3 = history.quantile([0.25, 0.75])
iqr    = q3 - q1
lower  = q1 - k * iqr   # k = 1.5
upper  = q3 + k * iqr
```

### `detect(lookback_days=30) -> list[AnomalyResult]`

Looks at transactions in the past `lookback_days` and compares each to the historical bounds computed from all prior transactions in that category. Returns `AnomalyResult` objects:

```python
@dataclass
class AnomalyResult:
    transaction_id: int
    merchant: str
    amount: float
    category: str
    expected_range: tuple[float, float]
    severity: str          # "mild" or "high"
    message: str           # human-readable explanation
```

Severity is `"high"` when `amount > upper * 2`, `"mild"` otherwise.

**Example:** "Amazon $847.32 in GENERAL_MERCHANDISE — 3.1× above your typical range ($42–$280)"

---

## RecurringDetector

Detects subscriptions, rent, utilities, and other regular charges.

### Algorithm

1. Group transactions by `(merchant_name, category)` pairs
2. Within each group, cluster by amount (±5% tolerance) to handle slight price variations
3. For clusters with ≥ 2 occurrences, compute the mean gap between consecutive dates
4. Match the mean gap against known frequency buckets:

```python
FREQUENCY_DAYS = {
    "weekly":    7,
    "biweekly":  14,
    "monthly":   30,
    "quarterly": 91,
    "annual":    365,
}
```

5. Confidence = `1 - (gap_std / gap_mean)`, clamped to [0, 1]. High confidence means very regular timing.

### `detect_recurring() -> list[RecurringItem]`

```python
@dataclass
class RecurringItem:
    merchant: str
    amount: float
    frequency: str           # "monthly", "weekly", etc.
    last_date: date
    next_expected_date: date
    confidence: float        # 0.0–1.0
```

Items with `confidence ≥ 0.7` appear in the Dashboard Insights panel. All items are available in the Reports tab.

---

## Categorizer ML

After the user accumulates enough category overrides, the app trains a local classifier to auto-suggest categories for new transactions on the next sync.

### Training trigger

Training runs automatically after every sync when:
- `COUNT(user_category IS NOT NULL) >= MIN_OVERRIDES_FOR_ML` (50)
- At least `ML_RETRAIN_INTERVAL` (20) new overrides since last training

### Model

```python
from sklearn.pipeline import Pipeline
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

pipeline = Pipeline([
    ("tfidf", TfidfVectorizer(ngram_range=(1, 2), max_features=5000)),
    ("clf",   LogisticRegression(max_iter=1000, C=1.0)),
])

# Feature: concatenated transaction name + merchant name
X = [f"{name} {merchant}" for name, merchant in training_data]
y = user_category_labels

pipeline.fit(X, y)
joblib.dump(pipeline, config.MODEL_PATH)
```

### Prediction

```python
def predict_category(transaction_name, merchant_name) -> str | None:
    text = f"{transaction_name} {merchant_name}"
    proba = pipeline.predict_proba([text])[0]
    if proba.max() >= 0.6:
        return pipeline.classes_[proba.argmax()]
    return None   # below confidence threshold — leave uncategorized
```

Predictions appear as light-gray pre-filled suggestions in the Transactions tab. The user can accept or override them.

### Model persistence

The trained pipeline is saved to `data/category_model.pkl` (gitignored — contains your transaction patterns, not included in the public repo). It is automatically loaded at app startup if present and retrained as overrides accumulate.

---

## Dashboard Insights Panel

The Insights panel on the Dashboard aggregates output from all four ML components:

| Card type | Source | Shown when |
|-----------|--------|------------|
| Flagged transactions | `AnomalyDetector.detect()` | Any anomalies in past 30 days |
| Upcoming bills | `RecurringDetector` | confidence ≥ 0.7, due within 14 days |
| Over-budget warnings | `Forecaster.get_all_forecasts()` | forecast > budget for current month |
| Budget suggestions | `BudgetTracker.suggest_budgets()` | Always (based on 3-month history) |

Cards are regenerated each time the Dashboard tab is focused.
