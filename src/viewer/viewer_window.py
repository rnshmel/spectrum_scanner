import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication, QMainWindow, QTabWidget, QWidget
from PyQt6.QtGui import QPalette, QColor, QAction
from PyQt6.QtCore import Qt

# Import our tabs
from viewer.tabs.single_file import SingleFileTab
from viewer.tabs.multi_concurrent import MultiConcurrentTab
from viewer.tabs.temporal_overview import TemporalOverviewTab

class ViewerWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SDR Spectrum Viewer")
        self.setMinimumSize(600, 400)
        self.showMaximized()

        self.is_dark_mode = True
        app = QApplication.instance()
        self._default_palette = app.style().standardPalette() if app else self.style().standardPalette()

        self._init_ui()
        self.apply_theme()

    def _init_ui(self):
        menubar = self.menuBar()
        view_menu = menubar.addMenu('View')
        
        self.theme_action = QAction('Switch to Light Mode', self)
        self.theme_action.triggered.connect(self.toggle_theme)
        view_menu.addAction(self.theme_action)

        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.tab_single = SingleFileTab()
        self.tab_multi_concurrent = MultiConcurrentTab()
        self.tab_temporal = TemporalOverviewTab()

        self.tabs.addTab(self.tab_single, "Single File")
        self.tabs.addTab(self.tab_multi_concurrent, "Multi File")
        self.tabs.addTab(self.tab_temporal, "Subscan Spectrogram")

    def toggle_theme(self):
        self.is_dark_mode = not self.is_dark_mode
        self.theme_action.setText('Switch to Light Mode' if self.is_dark_mode else 'Switch to Dark Mode')
        self.apply_theme()
        
        self.tab_single.update_theme(self.is_dark_mode)
        self.tab_multi_concurrent.update_theme(self.is_dark_mode)
        self.tab_temporal.update_theme(self.is_dark_mode)

    def apply_theme(self):
        palette = QPalette()
        
        if self.is_dark_mode:
            palette.setColor(QPalette.ColorRole.Window, QColor(53, 53, 53))
            palette.setColor(QPalette.ColorRole.WindowText, Qt.GlobalColor.white)
            palette.setColor(QPalette.ColorRole.Base, QColor(25, 25, 25))
            palette.setColor(QPalette.ColorRole.AlternateBase, QColor(53, 53, 53))
            palette.setColor(QPalette.ColorRole.ToolTipBase, Qt.GlobalColor.white)
            palette.setColor(QPalette.ColorRole.ToolTipText, Qt.GlobalColor.white)
            palette.setColor(QPalette.ColorRole.Text, Qt.GlobalColor.white)
            palette.setColor(QPalette.ColorRole.Button, QColor(53, 53, 53))
            palette.setColor(QPalette.ColorRole.ButtonText, Qt.GlobalColor.white)
            palette.setColor(QPalette.ColorRole.BrightText, Qt.GlobalColor.red)
            palette.setColor(QPalette.ColorRole.Link, QColor(42, 130, 218))
            palette.setColor(QPalette.ColorRole.Highlight, QColor(42, 130, 218))
            palette.setColor(QPalette.ColorRole.HighlightedText, Qt.GlobalColor.black)
        else:
            palette = self._default_palette

        app = QApplication.instance()
        if app:
            app.setPalette(palette)
        self.setPalette(palette)
