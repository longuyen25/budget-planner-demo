"""
macOS "Liquid Glass" theme for the desktop app — the same visual language as
the Streamlit build's frosted-panel look (soft pastel backdrop, translucent
rounded cards, macOS system blue accent), adapted to what Qt Style Sheets can
actually render.

Honest limitation: Qt Widgets has no live backdrop-filter/blur — a QSS
"translucent" background shows whatever's *behind it in the same paint pass*
(the window's gradient), not a blurred view of overlapping content the way a
browser's backdrop-filter does. This gets the frosted-glass *look* (soft
translucency, rounded corners, soft borders, pastel wash) without the literal
blur-through effect.
"""

GLASS_QSS = """
QMainWindow, QDialog {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #e8f0ff, stop:0.45 #f1eafd, stop:0.75 #fdeeef, stop:1 #eaf6ec);
}

QWidget {
    color: #1d1d1f;
    font-family: -apple-system, ".AppleSystemUIFont", "SF Pro Text", "Helvetica Neue", sans-serif;
}

/* ── Tab bar: pill segmented control ─────────────────────────────────────── */
QTabWidget::pane {
    border: none;
    background: transparent;
    top: -1px;
}
QTabBar::tab {
    background: rgba(255, 255, 255, 140);
    border: 1px solid rgba(255, 255, 255, 170);
    border-radius: 10px;
    padding: 8px 18px;
    margin: 6px 3px;
    color: #3a3a3c;
    font-weight: 600;
}
QTabBar::tab:selected {
    background: #007AFF;
    color: white;
    border-color: #007AFF;
}
QTabBar::tab:hover:!selected {
    background: rgba(255, 255, 255, 200);
}

/* ── Buttons: translucent glass pills ────────────────────────────────────── */
QPushButton {
    background: rgba(0, 122, 255, 26);
    border: 1px solid rgba(0, 122, 255, 90);
    border-radius: 12px;
    padding: 6px 16px;
    color: #007AFF;
    font-weight: 600;
}
QPushButton:hover {
    background: rgba(0, 122, 255, 55);
}
QPushButton:pressed {
    background: rgba(0, 122, 255, 90);
    color: white;
}
QPushButton:disabled {
    color: #9a9a9e;
    border-color: rgba(0, 0, 0, 25);
    background: rgba(0, 0, 0, 12);
}

/* ── Frames / cards: frosted glass tiles ─────────────────────────────────── */
QFrame {
    background: rgba(255, 255, 255, 130);
    border: 1px solid rgba(255, 255, 255, 190);
    border-radius: 14px;
}

/* ── Inputs ───────────────────────────────────────────────────────────────── */
QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QTextEdit {
    background: rgba(255, 255, 255, 190);
    border: 1px solid rgba(0, 0, 0, 25);
    border-radius: 8px;
    padding: 4px 8px;
    selection-background-color: #007AFF;
}
QComboBox::drop-down, QDateEdit::drop-down {
    border: none;
    width: 20px;
}

/* ── Tables ───────────────────────────────────────────────────────────────── */
QTableWidget, QTableView, QTreeWidget {
    background: rgba(255, 255, 255, 170);
    alternate-background-color: rgba(255, 255, 255, 90);
    border: 1px solid rgba(255, 255, 255, 190);
    border-radius: 10px;
    gridline-color: rgba(0, 0, 0, 15);
    selection-background-color: rgba(0, 122, 255, 60);
    selection-color: #1d1d1f;
}
QHeaderView::section {
    background: rgba(255, 255, 255, 150);
    border: none;
    border-bottom: 1px solid rgba(0, 0, 0, 25);
    padding: 6px;
    font-weight: 600;
    color: #3a3a3c;
}

/* ── Toolbar / status bar ─────────────────────────────────────────────────── */
QToolBar {
    background: rgba(255, 255, 255, 110);
    border: none;
    spacing: 6px;
    padding: 4px;
}
QStatusBar {
    background: rgba(255, 255, 255, 110);
    border-top: 1px solid rgba(0, 0, 0, 15);
}

/* ── Scrollbars: slim and unobtrusive ────────────────────────────────────── */
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: rgba(0, 0, 0, 60);
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: rgba(0, 0, 0, 60);
    border-radius: 5px;
    min-width: 24px;
}
"""
