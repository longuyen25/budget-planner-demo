from PyQt6.QtWidgets import QLabel
from PyQt6.QtCore import Qt


class CurrencyLabel(QLabel):
    def __init__(self, amount: float = 0.0, color: str = "black", parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.set_amount(amount, color)

    def set_amount(self, amount: float, color: str = "black"):
        sign = "-" if amount < 0 else ""
        self.setText(f"{sign}${abs(amount):,.2f}")
        self.setStyleSheet(f"color: {color}; font-weight: bold;")
