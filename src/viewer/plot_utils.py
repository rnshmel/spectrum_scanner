from PyQt6.QtWidgets import QVBoxLayout, QHBoxLayout, QPushButton, QSizePolicy
import pyqtgraph as pg

DARK_PLOT_BG = '#1e1e1e'
DARK_GRID_COLOR = '#383838'
LIGHT_PLOT_BG = '#ffffff'
LIGHT_GRID_COLOR = '#d8d8d8'


def apply_opaque_grid(plot_widget, hex_color: str):
    """Render major-only opaque gridlines behind the plot to avoid alpha-blending overhead."""
    plot_widget.showGrid(x=True, y=True, alpha=0.3)
    grid_pen = pg.mkPen(hex_color, width=1)
    for axis_name in ('left', 'bottom'):
        ax = plot_widget.getAxis(axis_name)
        ax.setTickPen(grid_pen)
        ax.setStyle(tickAlpha=255, maxTickLevel=1)
        ax.setZValue(-1000)


def style_y_zoom_buttons(btn_in: QPushButton, btn_out: QPushButton, is_dark: bool):
    """Apply DPI-scaled stylesheet to the floating Y-axis zoom overlay buttons."""
    if is_dark:
        btn_style = """
            QPushButton {
                background-color: #3c3c3c;
                color: white;
                font-weight: bold;
                font-size: 12pt;
                border: 1px solid #555555;
                border-radius: 4px;
                padding: 2px 10px;
            }
            QPushButton:hover { background-color: #5a5a5a; }
        """
    else:
        btn_style = """
            QPushButton {
                background-color: #e8e8e8;
                color: #111111;
                font-weight: bold;
                font-size: 12pt;
                border: 1px solid #aaaaaa;
                border-radius: 4px;
                padding: 2px 10px;
            }
            QPushButton:hover { background-color: #d0d0d0; }
        """
    btn_in.setStyleSheet(btn_style)
    btn_out.setStyleSheet(btn_style)


def create_y_zoom_overlay(plot_widget, on_zoom_in, on_zoom_out, is_dark: bool = True):
    """Create top-right floating +/- Y-axis zoom buttons inside a PlotWidget."""
    overlay_layout = QVBoxLayout(plot_widget)
    overlay_layout.setContentsMargins(0, 10, 10, 0)

    btn_row = QHBoxLayout()
    btn_row.addStretch(1)

    btn_y_in = QPushButton("+")
    btn_y_out = QPushButton("-")
    btn_y_in.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    btn_y_out.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    style_y_zoom_buttons(btn_y_in, btn_y_out, is_dark)

    btn_y_in.clicked.connect(on_zoom_in)
    btn_y_out.clicked.connect(on_zoom_out)

    btn_row.addWidget(btn_y_in)
    btn_row.addWidget(btn_y_out)

    overlay_layout.addLayout(btn_row)
    overlay_layout.addStretch(1)
    return btn_y_in, btn_y_out
