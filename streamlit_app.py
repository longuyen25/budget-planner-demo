"""
Debt Planner — simplified debt-payoff build (Streamlit entry point).

Launch with:  streamlit run streamlit_app.py

Three focused screens: drop statements in a folder → see your debt trajectory →
follow the recommended payoff plan. See the `debt-focus` branch plan for details.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import streamlit as st

from app.database.connection import Database
from app.config import DEBT_DB_PATH
from app.pipeline.transform import TransformPipeline

st.set_page_config(
    page_title="Debt Planner",
    layout="wide",
    page_icon="💳",
    initial_sidebar_state="expanded",
)

# ── macOS "Liquid Glass" look ────────────────────────────────────────────────
# Streamlit's config.toml only sets flat colors — the actual frosted-panel
# blur, translucency, and SF-Pro font stack are CSS-only, so they're injected
# here. This block runs on every page (streamlit_app.py is re-executed on
# every navigation), so it applies globally without repeating it per page.
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

html, body, [class*="css"] {
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", sans-serif !important;
}

/* Vivid, fixed color-wash backdrop — glass only reads as "glass" when there's
   something colorful underneath for the blur to catch. Painted on <html> (not
   a pseudo-element on a Streamlit container) so it can't get hidden behind an
   opaque background on one of Streamlit's own nested wrapper divs. */
html {
    background:
        radial-gradient(ellipse 900px 700px at 8% -5%,  rgba(0, 122, 255, 0.35) 0%, transparent 60%),
        radial-gradient(ellipse 800px 700px at 100% 10%, rgba(191, 90, 242, 0.30) 0%, transparent 60%),
        radial-gradient(ellipse 900px 800px at 20% 110%, rgba(255, 105, 97, 0.22) 0%, transparent 60%),
        radial-gradient(ellipse 700px 700px at 90% 100%, rgba(52, 199, 89, 0.22) 0%, transparent 60%),
        #eef0f5 !important;
    background-attachment: fixed !important;
}
[data-testid="stAppViewContainer"],
[data-testid="stApp"],
[data-testid="stMain"],
[data-testid="stHeader"],
.stApp {
    background: transparent !important;
}

/* Sidebar as a frosted glass panel */
[data-testid="stSidebar"] {
    background: rgba(255, 255, 255, 0.35);
    backdrop-filter: blur(30px) saturate(180%);
    -webkit-backdrop-filter: blur(30px) saturate(180%);
    border-right: 1px solid rgba(255, 255, 255, 0.5);
}

/* Metric tiles, dataframes, expanders, and containers get the glass card treatment */
[data-testid="stMetric"],
div[data-testid="stDataFrame"],
div[data-testid="stExpander"],
div[data-testid="stVerticalBlockBorderWrapper"] {
    background: rgba(255, 255, 255, 0.35);
    backdrop-filter: blur(24px) saturate(180%);
    -webkit-backdrop-filter: blur(24px) saturate(180%);
    border: 1px solid rgba(255, 255, 255, 0.6);
    border-radius: 16px;
    box-shadow: 0 8px 32px rgba(31, 38, 135, 0.12);
    padding: 0.75rem;
}

[data-testid="stMetric"] {
    padding: 1rem 1.25rem;
}

/* Buttons — pill-shaped, translucent, macOS-blue accent */
.stButton > button, .stDownloadButton > button {
    border-radius: 999px;
    border: 1px solid rgba(0, 122, 255, 0.25);
    background: rgba(0, 122, 255, 0.08);
    backdrop-filter: blur(10px);
    transition: background 0.15s ease;
}
.stButton > button:hover, .stDownloadButton > button:hover {
    background: rgba(0, 122, 255, 0.16);
    border-color: rgba(0, 122, 255, 0.4);
}

/* Tabs as a segmented glass control */
.stTabs [data-baseweb="tab-list"] {
    background: rgba(255, 255, 255, 0.5);
    backdrop-filter: blur(16px);
    border-radius: 12px;
    padding: 4px;
    gap: 4px;
}
.stTabs [data-baseweb="tab"] {
    border-radius: 8px;
}

/* Headings tightened up, Apple near-black */
h1, h2, h3 { color: #1d1d1f; letter-spacing: -0.02em; }
</style>
""", unsafe_allow_html=True)

@st.cache_resource
def _open_db() -> Database:
    db = Database(DEBT_DB_PATH)
    try:
        TransformPipeline().silver_to_gold(db)
    except Exception:
        pass
    return db

if "db" not in st.session_state:
    st.session_state.db = _open_db()

pages = [
    st.Page("pages/1_Statements.py",          title="Statements",      icon="📥"),
    st.Page("pages/2_Debt_Trajectory.py",     title="Debt Trajectory", icon="📉"),
    st.Page("pages/3_Payoff_Amortization.py", title="Payoff Plan",     icon="💳"),
]

pg = st.navigation(pages)
pg.run()
