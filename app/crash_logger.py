"""
Crash and error logging for unhandled exceptions, Qt fatal messages,
and C-level crashes (segfault / SIGABRT).

Call install() once at the top of main() before creating QApplication.
Logs are written to data/crash.log (capped at 2 MB, one backup kept).
"""
import faulthandler
import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _setup_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("budget_planner.crash")
    logger.setLevel(logging.DEBUG)
    if logger.handlers:
        return logger  # already installed (e.g. called twice)

    fmt = logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        log_path, maxBytes=2 * 1024 * 1024, backupCount=1, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    # Mirror to stderr so the terminal shows errors during development
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(fmt)
    stderr_handler.setLevel(logging.WARNING)
    logger.addHandler(stderr_handler)

    return logger


def install(log_path: Path) -> None:
    logger = _setup_logger(log_path)
    logger.info("=== Budget Planner starting ===")

    # ── 1. faulthandler: C-level crashes (segfault, SIGABRT) ─────────────────
    # Opens its own file handle so the OS flushes it on hard crash.
    fault_log = open(log_path, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    faulthandler.enable(file=fault_log, all_threads=True)

    # ── 2. Unhandled Python exceptions ───────────────────────────────────────
    def _excepthook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        tb_str = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("Unhandled exception:\n%s", tb_str)
        # Also show a Qt dialog if the application is already running
        try:
            from PyQt6.QtWidgets import QApplication, QMessageBox
            app = QApplication.instance()
            if app:
                msg = QMessageBox()
                msg.setIcon(QMessageBox.Icon.Critical)
                msg.setWindowTitle("Unexpected Error")
                msg.setText(
                    "Budget Planner encountered an unexpected error and needs to close.\n\n"
                    f"Details have been saved to:\n{log_path}"
                )
                msg.setDetailedText(tb_str)
                msg.exec()
        except Exception:
            pass

    sys.excepthook = _excepthook

    # ── 3. Qt message handler: catches qFatal / qCritical from C++ layer ─────
    try:
        from PyQt6.QtCore import qInstallMessageHandler, QtMsgType

        def _qt_message_handler(msg_type, context, message):
            if msg_type == QtMsgType.QtDebugMsg:
                logger.debug("[Qt] %s", message)
            elif msg_type == QtMsgType.QtInfoMsg:
                logger.info("[Qt] %s", message)
            elif msg_type == QtMsgType.QtWarningMsg:
                logger.warning("[Qt] %s", message)
            elif msg_type == QtMsgType.QtCriticalMsg:
                logger.error("[Qt critical] %s", message)
            elif msg_type == QtMsgType.QtFatalMsg:
                logger.critical("[Qt fatal] %s", message)

        qInstallMessageHandler(_qt_message_handler)
    except Exception as exc:
        logger.warning("Could not install Qt message handler: %s", exc)

    logger.debug("Crash logger installed (log: %s)", log_path)
