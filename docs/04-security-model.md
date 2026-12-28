# Security Model

## What is and isn't stored

| Data | Stored? | Where |
|------|---------|-------|
| Bank username / password | **Never** | Not collected — data comes from downloaded statement files only |
| Transaction data | Yes, plaintext | `data/budget.duckdb` |

## Network Traffic

The app makes **no outbound network connections**. All data comes from files you download from your bank and place in `~/Documents/bank_statements/`.

No analytics, no telemetry, no cloud sync.

## What's Gitignored

```
data/             # DuckDB database files
*.duckdb          # Database files
*.pkl             # Trained ML model (contains merchant name patterns)
```

The `sample_data/` directory (synthetic data only) and `docs/` are committed and safe to publish.
