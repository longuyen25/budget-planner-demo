"""
Budget Planner — application entry point.

Startup sequence:
  1. Install crash logger to data/crash.log.
  2. Open the DuckDB database (budget.duckdb or demo.duckdb).
  3. Show the main window.

Run in demo mode:
    python main.py --demo

Run in real mode:
    python main.py
"""
import sys

try:
    # Renames the OS-level process (what macOS shows in the Dock tooltip,
    # Force Quit, and Activity Monitor) away from the generic "python3.12" —
    # must run before QApplication is created to take effect.
    import setproctitle
    setproctitle.setproctitle("Budget Planner")
except ImportError:
    pass

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from app import config
from app.crash_logger import install as install_crash_logger

install_crash_logger(config.DATA_DIR / "crash.log")
from app.database.connection import Database
from app.ui.main_window import MainWindow
from app.ui.theme import GLASS_QSS


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Budget Planner")
    app.setOrganizationName("Local")
    app.setStyleSheet(GLASS_QSS)

    icon_path = config.BASE_DIR / "app" / "resources" / "app_icon_512.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    demo_mode = "--demo" in sys.argv
    db_path = config.DEMO_DB_PATH if demo_mode else config.DB_PATH
    db = Database(db_path)

    window = MainWindow(db, demo_mode=demo_mode)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
