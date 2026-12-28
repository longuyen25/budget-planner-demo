import pytest
from datetime import date, timedelta
from tests.conftest import insert_account, insert_transaction
from app.analysis.forecaster import Forecaster
from app.analysis.anomaly import AnomalyDetector
from app.analysis.recurring import RecurringDetector


def seed_category(db, account_id, category, merchant, amount, months, spread_days=1):
    """Insert one transaction per month for a given category."""
    today = date.today()
    for m in range(months):
        txn_date = date(today.year, today.month, 1) - timedelta(days=30 * m + spread_days)
        insert_transaction(db, account_id, amount=amount, category=category,
                           merchant=merchant, txn_date=txn_date,
                           plaid_id=f"{merchant}_{m}_{amount}")


class TestForecaster:
    def test_forecast_month_end_positive(self, db):
        acc_id = insert_account(db)
        seed_category(db, acc_id, "FOOD_AND_DRINK", "Chipotle", 50.0, months=4)
        forecaster = Forecaster(db)
        result = forecaster.forecast_month_end("FOOD_AND_DRINK", date.today())
        assert result is None or result >= 0

    def test_forecast_falls_back_insufficient_data(self, db):
        acc_id = insert_account(db)
        seed_category(db, acc_id, "RARE_CAT", "SomeMerchant", 100.0, months=1)
        forecaster = Forecaster(db)
        result = forecaster.forecast_next_month("RARE_CAT")
        assert result is None or result >= 0

    def test_get_all_forecasts_returns_dataframe(self, db):
        acc_id = insert_account(db)
        seed_category(db, acc_id, "FOOD_AND_DRINK", "Starbucks", 30.0, months=4)
        forecaster = Forecaster(db)
        df = forecaster.get_all_forecasts(date.today())
        assert "category" in df.columns
        assert "eom_forecast" in df.columns
        assert "next_month_forecast" in df.columns

    def test_no_data_returns_none(self, db):
        forecaster = Forecaster(db)
        result = forecaster.forecast_next_month("DOES_NOT_EXIST")
        assert result is None


class TestAnomalyDetector:
    def test_no_anomalies_uniform_data(self, db):
        acc_id = insert_account(db)
        today = date.today()
        # 30 transactions at the same amount in the past
        for i in range(30):
            txn_date = today - timedelta(days=i + 10)
            insert_transaction(db, acc_id, amount=50.0, category="FOOD_AND_DRINK",
                               merchant="Chipotle", txn_date=txn_date, plaid_id=f"uniform_{i}")
        # One recent transaction at same amount — should not be flagged
        insert_transaction(db, acc_id, amount=50.0, category="FOOD_AND_DRINK",
                           merchant="Chipotle", txn_date=today, plaid_id="recent_ok")
        detector = AnomalyDetector(db)
        results = detector.detect(lookback_days=5)
        assert len(results) == 0

    def test_detects_spike(self, db):
        acc_id = insert_account(db)
        today = date.today()
        # History: 30 small transactions
        for i in range(30):
            txn_date = today - timedelta(days=i + 10)
            insert_transaction(db, acc_id, amount=20.0, category="FOOD_AND_DRINK",
                               merchant="Chipotle", txn_date=txn_date, plaid_id=f"hist_{i}")
        # Recent: one massive spike
        insert_transaction(db, acc_id, amount=5000.0, category="FOOD_AND_DRINK",
                           merchant="Chipotle", txn_date=today, plaid_id="spike_txn")
        detector = AnomalyDetector(db)
        results = detector.detect(lookback_days=5)
        assert len(results) > 0
        assert results[0].amount == 5000.0

    def test_iqr_fallback_small_n(self, db):
        """IQR is used for n < MIN_TRANSACTIONS_FOR_ANOMALY (10) and can still flag spikes."""
        acc_id = insert_account(db)
        today = date.today()
        # 10 small historical transactions
        for i in range(10):
            txn_date = today - timedelta(days=i + 5)
            insert_transaction(db, acc_id, amount=10.0, category="RARE",
                               merchant="M", txn_date=txn_date, plaid_id=f"iqr_{i}")
        insert_transaction(db, acc_id, amount=1000.0, category="RARE",
                           merchant="M", txn_date=today, plaid_id="iqr_spike")
        detector = AnomalyDetector(db)
        results = detector.detect(lookback_days=3)
        assert len(results) > 0

    def test_single_transaction_not_flagged(self, db):
        """With only one transaction in history (the spike itself), IQR produces no signal."""
        acc_id = insert_account(db)
        today = date.today()
        # Only 1 transaction ever, and it's today — can't detect anomaly with no baseline
        insert_transaction(db, acc_id, amount=9999.0, category="NEWCAT",
                           merchant="X", txn_date=today, plaid_id="solo_txn")
        detector = AnomalyDetector(db)
        results = detector.detect(lookback_days=3)
        assert len(results) == 0


class TestRecurringDetector:
    def test_detects_monthly_subscription(self, db):
        acc_id = insert_account(db)
        today = date.today()
        for i in range(6):
            txn_date = today - timedelta(days=30 * i)
            insert_transaction(db, acc_id, amount=15.99, category="ENTERTAINMENT",
                               merchant="Netflix", txn_date=txn_date, plaid_id=f"nflx_{i}")
        detector = RecurringDetector(db)
        results = detector.detect_recurring()
        netflix = [r for r in results if r.merchant == "Netflix"]
        assert len(netflix) > 0
        assert netflix[0].frequency == "monthly"

    def test_no_recurring_random_merchants(self, db):
        acc_id = insert_account(db)
        today = date.today()
        merchants = ["Walmart", "Target", "Amazon", "BestBuy", "Costco"]
        for i, m in enumerate(merchants):
            insert_transaction(db, acc_id, amount=float(50 + i * 13),
                               category="GENERAL_MERCHANDISE", merchant=m,
                               txn_date=today - timedelta(days=i * 7), plaid_id=f"rand_{i}")
        detector = RecurringDetector(db)
        results = detector.detect_recurring()
        assert len(results) == 0

    def test_confidence_high_regular_interval(self, db):
        acc_id = insert_account(db)
        today = date.today()
        for i in range(6):
            txn_date = today - timedelta(days=30 * i)
            insert_transaction(db, acc_id, amount=12.99, category="ENTERTAINMENT",
                               merchant="Spotify", txn_date=txn_date, plaid_id=f"spot_{i}")
        detector = RecurringDetector(db)
        results = detector.detect_recurring()
        spotify = [r for r in results if r.merchant == "Spotify"]
        assert len(spotify) > 0
        assert spotify[0].confidence >= 0.7

    def test_amount_tolerance(self, db):
        """Transactions within ±5% of each other should be grouped."""
        acc_id = insert_account(db)
        today = date.today()
        amounts = [99.99, 100.00, 101.00, 99.50, 100.49, 98.99]
        for i, amt in enumerate(amounts):
            txn_date = today - timedelta(days=30 * i)
            insert_transaction(db, acc_id, amount=amt, category="HEALTHCARE",
                               merchant="CVS", txn_date=txn_date, plaid_id=f"cvs_{i}")
        detector = RecurringDetector(db)
        results = detector.detect_recurring()
        cvs = [r for r in results if r.merchant == "CVS"]
        assert len(cvs) > 0
