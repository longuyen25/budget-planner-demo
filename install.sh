#!/bin/bash
# Budget Planner — one-time setup script
# Run from the project directory: bash install.sh

set -e

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

BOLD="\033[1m"
GREEN="\033[0;32m"
YELLOW="\033[0;33m"
RED="\033[0;31m"
RESET="\033[0m"

step() { echo -e "\n${BOLD}▶ $1${RESET}"; }
ok()   { echo -e "  ${GREEN}✓ $1${RESET}"; }
warn() { echo -e "  ${YELLOW}⚠ $1${RESET}"; }
die()  { echo -e "\n${RED}✗ Error: $1${RESET}\n"; exit 1; }

echo -e "\n${BOLD}Budget Planner — Setup${RESET}"
echo "Project directory: $PROJECT_DIR"

# ── Python version check ───────────────────────────────────────────────────────
step "Checking Python version"
PYTHON=$(command -v python3 || command -v python || die "Python not found. Install Python 3.11+ from python.org")
PY_VER=$("$PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PY_MAJOR=$("$PYTHON" -c "import sys; print(sys.version_info.major)")
PY_MINOR=$("$PYTHON" -c "import sys; print(sys.version_info.minor)")

if [ "$PY_MAJOR" -lt 3 ] || { [ "$PY_MAJOR" -eq 3 ] && [ "$PY_MINOR" -lt 11 ]; }; then
    die "Python 3.11+ required. Found Python $PY_VER. Install from python.org"
fi
ok "Python $PY_VER"

# ── Virtual environment ────────────────────────────────────────────────────────
step "Setting up virtual environment"
if [ ! -d ".venv" ]; then
    "$PYTHON" -m venv .venv
    ok "Created .venv"
else
    ok ".venv already exists"
fi

source .venv/bin/activate

# ── Dependencies ───────────────────────────────────────────────────────────────
step "Installing dependencies"
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt
ok "All packages installed"

# ── Demo data ──────────────────────────────────────────────────────────────────
step "Generating demo data"
python scripts/seed_demo.py
ok "Demo database ready"

# ── .env file ─────────────────────────────────────────────────────────────────
step "Checking configuration"
if [ ! -f ".env" ]; then
    cp .env.example .env
    warn ".env created from template — add your Plaid credentials to connect real bank accounts"
    warn "See docs/03-plaid-setup.md for instructions"
else
    ok ".env already configured"
fi

# ── Desktop launchers ─────────────────────────────────────────────────────────
step "Creating Desktop launchers"

DESKTOP="$HOME/Desktop"

cat > "$DESKTOP/Budget Planner.command" << EOF
#!/bin/bash
cd "$PROJECT_DIR"
source .venv/bin/activate
python main.py
EOF
chmod +x "$DESKTOP/Budget Planner.command"
ok "Budget Planner.command → Desktop"

cat > "$DESKTOP/Budget Planner - Demo.command" << EOF
#!/bin/bash
cd "$PROJECT_DIR"
source .venv/bin/activate
python main.py --demo
EOF
chmod +x "$DESKTOP/Budget Planner - Demo.command"
ok "Budget Planner - Demo.command → Desktop"

# ── Done ───────────────────────────────────────────────────────────────────────
echo -e "\n${GREEN}${BOLD}Setup complete!${RESET}\n"
echo "  Demo mode (no setup needed):"
echo "    Double-click  →  Budget Planner - Demo  on your Desktop"
echo ""
echo "  Real bank accounts:"
echo "    1. Get free Plaid API keys at dashboard.plaid.com"
echo "    2. Add them to: $PROJECT_DIR/.env"
echo "    3. Double-click  →  Budget Planner  on your Desktop"
echo ""
echo "  See docs/03-plaid-setup.md for Plaid setup instructions."
echo ""
