"""Statements — passive auto-ingest status. Drop files in the folder; the app does the rest."""
import subprocess
import sys

import pandas as pd
import streamlit as st

from app.analysis.folder_ingest import scan_folder
from app.database.queries import get_debt_accounts, get_active_accounts

db = st.session_state.db

st.title("📥 Statements")
st.caption("Drop downloaded bank & credit-card statements into the folder below. "
           "Accounts are recognized automatically — no renaming, no manual assignment.")


def _run_scan():
    return scan_folder(db)


# Scan once per session on first load; the button forces a re-scan.
if "ingest_report" not in st.session_state:
    with st.spinner("Scanning for new statements…"):
        st.session_state.ingest_report = _run_scan()

report = st.session_state.ingest_report

# ── Folder location ───────────────────────────────────────────────────────────
c1, c2 = st.columns([4, 1])
c1.code(report.folder, language=None)
if c2.button("📂 Open folder", width="stretch"):
    try:
        opener = "open" if sys.platform == "darwin" else ("explorer" if sys.platform.startswith("win") else "xdg-open")
        subprocess.Popen([opener, report.folder])
    except Exception as exc:
        st.warning(f"Couldn't open the folder automatically: {exc}")

if st.button("🔄 Rescan now", type="primary"):
    with st.spinner("Rescanning…"):
        st.session_state.ingest_report = _run_scan()
    st.rerun()

st.divider()

# ── This scan's results ───────────────────────────────────────────────────────
m1, m2, m3 = st.columns(3)
m1.metric("Files imported", report.files_imported)
m2.metric("New transactions", report.total_new_txns)
m3.metric("Accounts created", len(report.created_accounts))

if report.created_accounts:
    st.success("Auto-created account(s): " + ", ".join(report.created_accounts))

if report.imported:
    with st.expander("Imported this scan", expanded=bool(report.imported)):
        imp = pd.DataFrame(report.imported).rename(columns={
            "filename": "File", "account": "Account", "count": "New txns", "created": "New account",
        })
        st.dataframe(imp, width="stretch", hide_index=True)

if report.failed:
    st.error("Some files couldn't be parsed:")
    for name, err in report.failed:
        st.write(f"• **{name}** — {err}")

st.divider()

# ── Recognized accounts ───────────────────────────────────────────────────────
st.subheader("Accounts")
accts = get_active_accounts(db)
if accts.empty:
    st.info("No accounts yet. Drop a statement into the folder above and rescan.")
else:
    debt = get_debt_accounts(db).set_index("id")
    view = accts[["name", "institution_name", "type", "subtype", "current_balance",
                  "interest_rate", "min_payment"]].copy()
    view = view.rename(columns={
        "name": "Account", "institution_name": "Institution", "type": "Type",
        "subtype": "Subtype", "current_balance": "Balance",
        "interest_rate": "APR", "min_payment": "Min payment",
    })
    view["Balance"] = view["Balance"].apply(lambda v: f"${abs(v):,.2f}" if pd.notna(v) else "—")
    view["APR"] = view["APR"].apply(lambda v: f"{v*100:.2f}%" if pd.notna(v) and v else "—")
    view["Min payment"] = view["Min payment"].apply(lambda v: f"${v:,.2f}" if pd.notna(v) and v else "—")
    st.dataframe(view, width="stretch", hide_index=True)
    st.caption("APR, balance and minimums for credit cards are read straight from the statement PDFs. "
               "Adjust them on the Payoff Plan page if anything looks off.")
