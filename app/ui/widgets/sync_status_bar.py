from PyQt6.QtWidgets import QWidget, QHBoxLayout, QLabel, QProgressBar
from PyQt6.QtCore import Qt


class SyncStatusBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)

        self._label = QLabel("Ready")
        self._spinner = QProgressBar()
        self._spinner.setRange(0, 0)
        self._spinner.setFixedWidth(80)
        self._spinner.setFixedHeight(14)
        self._spinner.setVisible(False)

        layout.addWidget(self._label)
        layout.addStretch()
        layout.addWidget(self._spinner)

    def set_syncing(self, message: str = "Syncing…"):
        self._label.setText(message)
        self._spinner.setVisible(True)

    def set_ready(self, message: str = "Ready"):
        self._label.setText(message)
        self._spinner.setVisible(False)

    def set_error(self, message: str):
        self._label.setText(f"Error: {message}")
        self._label.setStyleSheet("color: red;")
        self._spinner.setVisible(False)
