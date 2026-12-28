"""
Transaction category normalisation and ML auto-categorisation.

Two distinct systems:
  1. Rule-based normalisation (normalize) — maps SCREAMING_SNAKE_CASE category
     strings (from OFX/CSV/PDF parsers) into user-friendly display names.
     Called at bronze ingestion time for every transaction from every source.

  2. ML classifier (predict_category / train_classifier) — TF-IDF + logistic
     regression trained on the user's own category corrections stored in
     silver.transactions.user_category. Only activates after MIN_OVERRIDES_FOR_ML
     (50) corrections. Model persisted to data/category_model.pkl.

The ML model is confidence-gated at 0.60: predictions below that threshold are
suppressed so the user is not shown low-confidence suggestions.
"""
import pickle
from pathlib import Path
from typing import Optional

from app import config

CATEGORY_MAP: dict[str, str] = {
    "FOOD_AND_DRINK": "Dining & Groceries",
    "GROCERIES": "Dining & Groceries",
    "GENERAL_MERCHANDISE": "Shopping",
    "HOME_IMPROVEMENT": "Home Services",
    "MEDICAL": "Healthcare",
    "TRANSPORTATION": "Transport",
    "TRAVEL": "Travel",
    "RENT_AND_UTILITIES": "Utilities",
    "ENTERTAINMENT": "Entertainment",
    "PERSONAL_CARE": "Personal Care",
    "INCOME": "Income",
    "TRANSFER_IN": "Transfer",
    "TRANSFER_OUT": "Transfer",
    "LOAN_PAYMENTS": "Loan Payment",
    "BANK_FEES": "Bank Fees",
    "INTEREST": "Interest",
    "INTEREST_CHARGE": "Interest",
    "INTEREST_PAYMENT": "Interest",
    "FINANCE_CHARGE": "Interest",
    "FINANCE_CHARGES": "Interest",
}


def normalize(category: Optional[str]) -> str:
    """Map a SCREAMING_SNAKE_CASE category string to a display-friendly name.

    Falls back to title-casing the raw value if it's not in CATEGORY_MAP.
    Returns "Other" for None or empty string.
    """
    if not category:
        return "Other"
    return CATEGORY_MAP.get(category.upper(), category.replace("_", " ").title())


_KEYWORD_RULES: list[tuple[str, list[str]]] = [
    ("Dining & Groceries", [
        "starbucks", "mcdonald", "chipotle", "doordash", "uber eats", "ubereats",
        "grubhub", "panera", "dunkin", "subway", "domino", "pizza", "taco bell",
        "chick-fil-a", "chickfila", "wendy", "burger king", "five guys", "shake shack",
        "panda express", "in-n-out", "wingstop", "popeyes", "denny", "ihop",
        "olive garden", "cheesecake factory", "red lobster", "outback",
        "applebee", "chili's", "cracker barrel", "waffle house", "sushi",
        "noodle", "ramen", "bbq", "diner", "bistro", "brasserie", "eatery",
        "restaurant", "cafe", "coffee", "bakery", "deli", "grill", "kitchen",
        "tavern", "bar & grill", "bar and grill", "arbys", "arby's", "dairy queen",
        "krispy kreme", "firehouse subs", "kfc", "whole foods", "kroger", "safeway",
        "trader joe", "albertsons", "publix", "aldi", "wegmans", "sprouts", "h-e-b",
        "meijer", "giant", "food lion", "stop & shop", "stop and shop",
        "market basket", "winn-dixie", "winco", "piggly wiggly", "grocery",
        "supermarket", "fresh market", "red robin", "texas roadhouse",
        "jimmy johns", "coldstone", "7-eleven",
    ]),
    ("Shopping", [
        "amazon", "walmart", "target", "costco", "ebay", "etsy", "best buy",
        "home depot", "lowe's", "lowes", "ikea", "wayfair", "overstock",
        "nordstrom", "macy's", "macys", "gap", "old navy", "h&m", "zara",
        "tj maxx", "tjmaxx", "marshalls", "ross stores", "dollar general",
        "dollar tree", "five below", "bed bath", "crate and barrel",
        "williams-sonoma", "pottery barn", "pier 1", "kohl's", "kohls",
        "jcpenney", "sears", "nike.com", "wm supercenter", "wmt ",
        "paypal purchase", "digital purchase", "paypal *",
    ]),
    ("Pet", [
        "chewy.com", "petco", "petsmart", "pet supplies",
    ]),
    ("Auto", [
        "autozone", "autowash", "o'reilly auto", "jiffy lube", "valvoline",
        "motor vehicle", "dmv fee",
    ]),
    ("Taxes", [
        "irs usataxpymt", "irs payment", "state tax pymt", "estimated tax",
        "freetaxusa",
    ]),
    ("Emergency Savings", [
        "emergency savings", "emergency fund",
    ]),
    ("Transport", [
        "ez pass", "ezpass", "fastrak", "shell", "chevron", "bp ",
        "exxon", "mobil", "sunoco", "valero", "marathon gas", "speedway",
        "circle k", "wawa", "kwik trip", "casey's", "pilot flying",
        "gas station", "metro card", "metrocard", "transit",
        "amtrak", "greyhound", "bart ", "mta ", "caltrain", "taxi",
        "express toll",
    ]),
    ("Entertainment", [
        "netflix", "spotify", "hulu", "disney+", "disneyplus", "apple tv",
        "hbo max", "hbomax", "paramount+", "peacock", "youtube premium",
        "youtubepremium",
        "amazon prime", "steam", "xbox", "playstation", "nintendo", "epic games",
        "amc theatre", "cinemark", "regal cinema", "fandango", "ticketmaster",
        "stubhub", "eventbrite", "concert", "live nation",
        "uber", "lyft", "parking",
        "apple.com/bill",
    ]),
    ("Healthcare", [
        "cvs", "walgreens", "rite aid", "kaiser", "cigna", "aetna",
        "blue cross", "bluecross", "optum", "humana", "united health",
        "pharmacy", "dental", "dentist", "orthodon", "vision", "optometrist",
        "medical", "clinic", "hospital", "urgent care", "lab corp", "quest diag",
        "fsa/hsa",
    ]),
    ("Travel", [
        "delta air", "american airlines", "united airlines", "southwest airlines",
        "jetblue", "alaska airlines", "spirit airlines", "frontier airlines",
        "marriott", "hilton", "hyatt", "ihg ", "best western", "holiday inn",
        "airbnb", "vrbo", "expedia", "booking.com", "hotels.com", "kayak",
        "hertz", "enterprise rent", "avis", "budget car", "national car",
        "airport", "airline", "lodging",
    ]),
    ("Electric", [
        "pg&e", "pge ", "con edison", "consolidated edison", "dominion energy",
        "duke energy", "southern company", "electric ", "gas & electric",
        "pacific gas", "xcel energy", "xcel ",
    ]),
    ("Water", [
        "water bill", "sewer", "trash", "waste management",
        "city utilities",
    ]),
    ("Internet", [
        "at&t", "att*", "att.com", "verizon", "t-mobile", "tmobile", "sprint",
        "comcast", "xfinity", "spectrum", "cox cable", "dish network",
        "internet service",
    ]),
    ("Income", [
        "direct deposit", "payroll", "salary", "ach credit", "ach dep", "tax refund",
        "stimulus", "social security", "unemployment", "dividend",
    ]),
    ("Transfer", [
        "zelle", "venmo", "paypal transfer", "cash app", "square cash",
        "wire transfer", "bank transfer", "account transfer",
    ]),
    ("Personal Care", [
        "salon", "barbershop", "barber", "spa ", "massage", "nail ", "beauty supply",
        "ulta", "sephora", "supercuts", "great clips",
    ]),
    ("Loan Payment", [
        "mortgage", "student loan", "navient", "sallie mae", "car payment",
        "auto loan", "loan payment", "pnc pymt", "pnc mortgage", "heloc", "home equity",
        "auto lease", "toyota financial", "honda financial", "ford credit",
        "chrysler capital", "gm financial", "carmax auto",
    ]),
    ("Bank Fees", [
        "monthly fee", "overdraft", "atm fee", "service charge", "maintenance fee",
        "late fee", "foreign transaction fee", "atm transaction fee",
    ]),
    ("Interest", [
        "interest charge", "interest charged", "purchase interest", "finance charge",
        "cash advance interest", "balance transfer interest", "interest payment",
        "interest fee",
    ]),
    ("HOA Fees", [
        "hoa", "homeowners assoc", "townhomes", "condo assoc", "rent payment",
        "property management",
    ]),
    ("Insurance", [
        "insurance", "geico", "progressive", "state farm", "allstate", "travelers",
        "farmers ins", "liberty mutual", "usaa", "pet insurance",
    ]),
    ("College Savings", [
        "529 plan", "college savings",
    ]),
    ("Kids Activities", [
        "dance academy", "dance studio", "swim lessons", "summer camp",
    ]),
    ("Daycare", [
        "tuition", "school of", "learning center", "montessori",
        "daycare", "preschool",
    ]),
    ("Bowling", [
        "bowlero", "bowling", "amf ",
    ]),
    ("Golf", [
        "golf", "topgolf",
    ]),
    ("Hobbies", [
        "hobby lobby", "gamestop", "trading card", "hobby",
    ]),
    ("Home Services", [
        "hvac", "plumbing", "electrician", "landscaping", "lawn care",
        "pest control", "rec center", "recreation center",
    ]),
    ("Debt Payment Plan", [
        "debt payment plan", "credit counseling",
    ]),
    ("Cash", [
        "atm withdrawal",
    ]),
]


def guess_category(name: str) -> Optional[str]:
    """Infer a display-category from a transaction name via keyword matching.

    Returns a display-friendly category name (e.g. "Dining") or None if no
    pattern matches. Used as a fallback when the bank does not supply a category.
    """
    lower = name.lower()
    for category, keywords in _KEYWORD_RULES:
        for kw in keywords:
            if kw in lower:
                return category
    return None


# Raw bank memos that mislabel what a payment is, keyed by a distinctive substring,
# e.g. ("examplebank pymt mortgage", "Example Bank Home Equity").
_MERCHANT_NAME_OVERRIDES: list[tuple[str, str]] = []


def guess_merchant_name(name: str) -> Optional[str]:
    """Fallback merchant name for transactions where the bank/Plaid supplied none."""
    lower = name.lower()
    for kw, merchant in _MERCHANT_NAME_OVERRIDES:
        if kw in lower:
            return merchant
    return None


def get_all_categories() -> list[str]:
    """Return the canonical list of category display names for UI dropdowns."""
    names = set(CATEGORY_MAP.values()) | {cat for cat, _ in _KEYWORD_RULES}
    return sorted(names) + ["Other"]


# ── Category grouping ───────────────────────────────────────────────────────
# Related categories are nested under a shared parent in category-picking UI
# (Expenses > Monthly Grid, Transactions filter/editor). Anything not listed
# here just shows up on its own.

CATEGORY_GROUPS: dict[str, list[str]] = {
    "Hobbies": ["Hobbies", "Golf", "Bowling"],
    "Kids": ["Kids Activities", "Daycare"],
    "Debt & Savings": ["Loan Payment", "Interest", "Debt Payment Plan",
                        "Emergency Savings", "College Savings"],
    "Utilities": ["Electric", "Water", "Internet"],
}


def grouped_categories(categories: list[str]) -> list[tuple[str, Optional[str], bool]]:
    """Order `categories` into (label, value, is_header) tuples for display.

    Grouped categories (see CATEGORY_GROUPS) appear under a non-selectable
    header row (value=None) with their members indented beneath, sorted
    before any ungrouped categories, which are left in their original order.
    """
    available = set(categories)
    group_of: dict[str, str] = {
        member: group for group, members in CATEGORY_GROUPS.items() for member in members
    }

    result: list[tuple[str, Optional[str], bool]] = []
    seen_groups: set[str] = set()
    ungrouped: list[str] = []

    for cat in categories:
        group = group_of.get(cat)
        if group is None:
            ungrouped.append(cat)
        elif group not in seen_groups:
            seen_groups.add(group)
            result.append((group, None, True))
            for member in CATEGORY_GROUPS[group]:
                if member in available:
                    result.append((f"    {member}", member, False))

    result.extend((cat, cat, False) for cat in ungrouped)
    return result


def predict_category(transaction_name: str, merchant_name: Optional[str] = None) -> Optional[str]:
    """Return a predicted category string, or None if the model is absent or confidence is low."""
    model_path = Path(config.MODEL_PATH)
    if not model_path.exists():
        return None
    try:
        with open(model_path, "rb") as f:
            model, vectorizer, threshold = pickle.load(f)
        text = f"{transaction_name} {merchant_name or ''}".strip()
        X = vectorizer.transform([text])
        proba = model.predict_proba(X)[0]
        max_proba = proba.max()
        if max_proba < threshold:
            return None
        return model.classes_[proba.argmax()]
    except Exception:
        return None


def train_classifier(db) -> bool:
    """Train and persist the TF-IDF + logistic regression category classifier.

    Requires at least MIN_OVERRIDES_FOR_ML user-corrected transactions in silver.
    Saves the (model, vectorizer, threshold) tuple to MODEL_PATH via pickle.
    Returns True if training succeeded, False if there is not enough data.
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.feature_extraction.text import TfidfVectorizer
    import pandas as pd

    df = db.df("""
        SELECT name, merchant_name, user_category
        FROM silver.transactions
        WHERE user_category IS NOT NULL AND user_category != ''
    """)
    if len(df) < config.MIN_OVERRIDES_FOR_ML:
        return False

    df["text"] = df["name"].fillna("") + " " + df["merchant_name"].fillna("")
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), max_features=5000)
    X = vectorizer.fit_transform(df["text"])
    model = LogisticRegression(max_iter=1000, C=1.0)
    model.fit(X, df["user_category"])

    with open(config.MODEL_PATH, "wb") as f:
        pickle.dump((model, vectorizer, 0.6), f)
    return True
