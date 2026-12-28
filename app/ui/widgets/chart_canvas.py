from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
import matplotlib.pyplot as plt


class ChartCanvas(FigureCanvasQTAgg):
    def __init__(self, parent=None, width=5, height=4):
        plt.style.use("seaborn-v0_8-whitegrid")
        self.fig = Figure(figsize=(width, height), tight_layout=True)
        self.axes = self.fig.add_subplot(111)
        super().__init__(self.fig)
        self.setParent(parent)

    def clear(self):
        self.axes.clear()
        self.draw()
