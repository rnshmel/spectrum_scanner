import os
import csv
import pyqtgraph as pg
import numpy as np
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QLabel, QFileDialog, QGroupBox, QColorDialog, QSlider,
                             QMessageBox, QComboBox, QSpinBox, QCheckBox, QDoubleSpinBox,
                             QDialog, QTableWidget, QTableWidgetItem, QHeaderView,
                             QScrollArea, QFrame, QProgressDialog, QSizePolicy, QSplitter)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer
from PyQt6.QtGui import QColor

from viewer.data_parser import DatFileParser
from viewer.dsp_utils import SpectrumFilters, downsample_peak
from viewer.plot_utils import (DARK_PLOT_BG, DARK_GRID_COLOR, LIGHT_PLOT_BG,
                               LIGHT_GRID_COLOR, apply_opaque_grid,
                               create_y_zoom_overlay, style_y_zoom_buttons)

# Horizontal split between Left (Visualization) and Right (Sidebar Controls)
# Setting SIDEBAR_PANEL_STRETCH = 0 lets the sidebar sit at natural sizeHint width
VIZ_PANEL_STRETCH = 1
SIDEBAR_PANEL_STRETCH = 0

# Vertical split inside Visualization panel: Main Plot vs. Minimap
MAIN_PLOT_STRETCH = 8
MINI_PLOT_STRETCH = 1

# Debounce delay (ms) before slicing/updating plot after pan/zoom
DEBOUNCE_MS = 100

# Extra frequency buffer ratio rendered on either side of the visible plot window
VIEW_BUFFER_RATIO = 0.25

# Max points rendered on the overview minimap
MINIMAP_MAX_POINTS = 5000


class NumericTableItem(QTableWidgetItem):
    def __init__(self, value, format_str="{:.2f}"):
        if isinstance(value, str):
            super().__init__(value)
            self.value = 0.0  # Fallback for text columns
        else:
            super().__init__(format_str.format(value))
            self.value = float(value)

    def __lt__(self, other):
        if isinstance(other, NumericTableItem) and not isinstance(self.value, str):
            return self.value < other.value
        return super().__lt__(other)


class MultiPeakTableDialog(QDialog):
    def __init__(self, title="Detected Signal Peaks", parent=None):
        super().__init__(parent)

        # Overwrite default QDialog flags entirely to force standard OS Window controls
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        self.setWindowTitle(title)
        self.resize(650, 600)

        layout = QVBoxLayout(self)
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Source Signal", "Frequency (MHz)", "Power (dB)", "Prominence (dB)", "Width (kHz)"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSortingEnabled(True)

        layout.addWidget(self.table)

        btn_layout = QHBoxLayout()
        self.btn_export = QPushButton("Export to CSV")
        self.btn_export.clicked.connect(self.export_csv)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_export)
        layout.addLayout(btn_layout)

    def update_data(self, all_peaks_data):
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(all_peaks_data))

        for row, peak in enumerate(all_peaks_data):
            self.table.setItem(row, 0, QTableWidgetItem(peak['source']))
            self.table.setItem(row, 1, NumericTableItem(peak['freq'], "{:.3f}"))
            self.table.setItem(row, 2, NumericTableItem(peak['power'], "{:.2f}"))
            self.table.setItem(row, 3, NumericTableItem(peak['prominence'], "{:.2f}"))
            self.table.setItem(row, 4, NumericTableItem(peak['width_khz'], "{:.1f}"))

        self.table.setSortingEnabled(True)

    def export_csv(self):
        if self.table.rowCount() == 0:
            QMessageBox.information(self, "Export", "No peak data available to export.")
            return

        path, _ = QFileDialog.getSaveFileName(self, "Export Peaks CSV", "concurrent_peaks.csv", "CSV Files (*.csv)")
        if path:
            try:
                with open(path, 'w', newline='') as f:
                    writer = csv.writer(f)
                    headers = [self.table.horizontalHeaderItem(i).text() for i in range(self.table.columnCount())]
                    writer.writerow(headers)
                    for row in range(self.table.rowCount()):
                        row_data = [self.table.item(row, col).text() if self.table.item(row, col) else "" for col in range(self.table.columnCount())]
                        writer.writerow(row_data)
                QMessageBox.information(self, "Export Successful", f"Saved to:\n{path}")
            except Exception as e:
                QMessageBox.critical(self, "Export Error", str(e))


class SignalSlotWidget(QFrame):
    data_changed = pyqtSignal()
    style_changed = pyqtSignal()
    visibility_changed = pyqtSignal()
    remove_requested = pyqtSignal(object)

    def __init__(self, slot_id, default_color):
        super().__init__()
        self.slot_id = slot_id

        self.setObjectName("SignalSlot")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Sunken)
        self.setStyleSheet("#SignalSlot { background-color: rgba(100, 100, 100, 20); border-radius: 5px; margin-bottom: 5px; }")

        self.parsed_data = None
        self.x_axis = None
        self.noise_floor = -100.0
        self.color = default_color
        self.opacity = 255
        self.is_visible = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        header_layout = QHBoxLayout()
        self.lbl_filename = QLabel(f"Slot {slot_id}: Empty")
        self.lbl_filename.setStyleSheet("font-weight: bold; color: #888;")
        self.lbl_filename.setWordWrap(True)

        self.btn_toggle_vis = QPushButton("Hide")
        self.btn_toggle_vis.setCheckable(True)
        self.btn_toggle_vis.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_toggle_vis.setStyleSheet("padding: 2px 8px;")
        self.btn_toggle_vis.setToolTip("Hide or show this plot (keeps data in memory)")
        self.btn_toggle_vis.toggled.connect(self._toggle_visibility)

        self.btn_remove = QPushButton("X")
        self.btn_remove.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_remove.setStyleSheet("color: #FF3333; font-weight: bold; padding: 2px 8px;")
        self.btn_remove.clicked.connect(lambda: self.remove_requested.emit(self))
        header_layout.addWidget(self.lbl_filename)
        header_layout.addWidget(self.btn_toggle_vis)
        header_layout.addWidget(self.btn_remove)

        self.lbl_meta = QLabel("Span: --")

        self.btn_load = QPushButton("Load File")
        self.btn_load.clicked.connect(self._load_file)

        style_layout = QHBoxLayout()
        self.btn_color = QPushButton("Color")
        self.btn_color.setStyleSheet(f"background-color: {self.color.name()}; color: black; font-weight: bold;")
        self.btn_color.clicked.connect(self._choose_color)

        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(0, 255)
        self.slider_opacity.setValue(self.opacity)
        self.slider_opacity.valueChanged.connect(self._change_opacity)

        style_layout.addWidget(self.btn_color)
        style_layout.addWidget(QLabel("Op:"))
        style_layout.addWidget(self.slider_opacity)

        layout.addLayout(header_layout)
        layout.addWidget(self.lbl_meta)
        layout.addWidget(self.btn_load)
        layout.addLayout(style_layout)

    def _load_file(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Open Scan File", "", "Data Files (*.dat)")
        if not file_path:
            return

        data = DatFileParser.parse(file_path)
        if not data:
            QMessageBox.critical(self, "Error", "Failed to parse .dat file.")
            return

        self.parsed_data = data
        self.lbl_filename.setText(os.path.basename(file_path))
        self._refresh_filename_style()
        self.lbl_meta.setText(f"{data.start_freq_mhz}M - {data.stop_freq_mhz}M")

        self.x_axis = np.linspace(data.start_freq_mhz, data.stop_freq_mhz, len(data.data_db), endpoint=False)
        self.noise_floor = float(np.min(data.data_db))

        self.data_changed.emit()

    def _refresh_filename_style(self):
        if not self.is_visible:
            self.lbl_filename.setStyleSheet("font-weight: bold; color: #666;")
        elif self.parsed_data:
            self.lbl_filename.setStyleSheet("font-weight: bold; color: #4CAF50;")
        else:
            self.lbl_filename.setStyleSheet("font-weight: bold; color: #888;")

    def _toggle_visibility(self, hidden: bool):
        self.is_visible = not hidden
        if hidden:
            self.btn_toggle_vis.setText("Show")
            self.btn_toggle_vis.setStyleSheet("padding: 2px 8px; color: #888;")
        else:
            self.btn_toggle_vis.setText("Hide")
            self.btn_toggle_vis.setStyleSheet("padding: 2px 8px;")
        self._refresh_filename_style()
        self.visibility_changed.emit()

    def _choose_color(self):
        c = QColorDialog.getColor(self.color, self, "Select Signal Color")
        if c.isValid():
            self.color = c
            self.btn_color.setStyleSheet(f"background-color: {self.color.name()}; color: black; font-weight: bold;")
            self.style_changed.emit()

    def _change_opacity(self, val):
        self.opacity = val
        self.style_changed.emit()


class MultiConcurrentTab(QWidget):
    def __init__(self):
        super().__init__()

        self.signal_slots = []
        self.slot_counter = 1
        self.color_palette = ['#00FF00', '#00FFFF', '#FF00FF', '#FFFF00', '#FF8C00']
        self.is_dark_mode = True
        self._last_x_range = None

        self.nf_color = QColor('#FFA500')
        self.nf_3db_color = QColor('#FF3333')

        # State for Headless Bulk Processing
        self.bulk_peaks = []
        self.bulk_file_count = 0

        # Completely separate Dialogs for Active vs Bulk data
        self.active_peak_dialog = MultiPeakTableDialog("Active Plotted Peaks", self)
        self.bulk_peak_dialog = MultiPeakTableDialog("Bulk Processed Peaks", self)

        # Timer for debouncing heavy array slicing across multiple layers
        self.update_timer = QTimer()
        self.update_timer.setSingleShot(True)
        self.update_timer.timeout.connect(self.refresh_plot_data)

        self._init_ui()
        self._add_signal_slot()
        self._add_signal_slot()

    def _init_ui(self):
        main_layout = QHBoxLayout(self)

        # Visualization panel
        viz_container = QWidget()
        plot_layout = QVBoxLayout(viz_container)
        plot_layout.setContentsMargins(0, 0, 0, 0)

        self.plot_widget = pg.PlotWidget(title="Concurrent Spectrum View")
        self.plot_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.plot_widget.setBackground(DARK_PLOT_BG)
        self.plot_widget.setLabel('left', 'Power', units='dB')
        self.plot_widget.setLabel('bottom', 'Frequency', units='MHz')
        apply_opaque_grid(self.plot_widget, DARK_GRID_COLOR)
        self.plot_widget.setMouseEnabled(x=True, y=False)

        self.ref_nf_curve = self.plot_widget.plot(dynamicRangeLimit=None)
        self.ref_nf_3db_curve = self.plot_widget.plot(dynamicRangeLimit=None)
        self.ref_nf_curve.setVisible(False)
        self.ref_nf_3db_curve.setVisible(False)

        # Floating Y-axis zoom overlay buttons
        self.btn_y_in, self.btn_y_out = create_y_zoom_overlay(
            self.plot_widget, self.manual_y_zoom_in, self.manual_y_zoom_out, is_dark=True
        )

        self.minimap_widget = pg.PlotWidget()
        self.minimap_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.minimap_widget.setBackground(DARK_PLOT_BG)
        self.minimap_widget.setLabel('bottom', 'Frequency Overview', units='MHz')
        self.minimap_widget.hideAxis('left')

        self.region = pg.LinearRegionItem(
            pen=pg.mkPen(color='w', width=3),
            hoverPen=pg.mkPen(color='#4CAF50', width=5)
        )
        self.region.setZValue(10)
        self.minimap_widget.addItem(self.region)

        self.region.sigRegionChanged.connect(self.on_region_changed)
        self.plot_widget.sigRangeChanged.connect(self.on_range_changed)

        plot_layout.addWidget(self.plot_widget, stretch=MAIN_PLOT_STRETCH)
        plot_layout.addWidget(self.minimap_widget, stretch=MINI_PLOT_STRETCH)

        # Sidebar Controls inside Scroll Area
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        scroll_content = QWidget()
        scroll_content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        cmd_layout = QVBoxLayout(scroll_content)
        cmd_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.sources_group = QGroupBox("Active View Ports (Plotted)")
        self.sources_layout = QVBoxLayout()

        self.btn_add_slot = QPushButton("+ Add Signal Slot")
        self.btn_add_slot.clicked.connect(self._add_signal_slot)

        self.sources_layout.addWidget(self.btn_add_slot)
        self.sources_group.setLayout(self.sources_layout)
        cmd_layout.addWidget(self.sources_group)

        view_group = QGroupBox("View Controls")
        view_layout = QVBoxLayout()

        btn_layout = QHBoxLayout()
        self.btn_autoscale_x = QPushButton("Fit All (X)")
        self.btn_autoscale_x.clicked.connect(self.autoscale_x)
        self.btn_autoscale_y = QPushButton("Auto Scale Y")
        self.btn_autoscale_y.clicked.connect(self.autoscale_y)
        btn_layout.addWidget(self.btn_autoscale_x)
        btn_layout.addWidget(self.btn_autoscale_y)

        y_opts_layout = QHBoxLayout()
        self.chk_auto_autoscale = QCheckBox("Auto auto-scale")
        self.chk_auto_autoscale.setChecked(True)
        self.chk_lock_y = QCheckBox("Lock Y-Axis (X-Only Zoom)")
        self.chk_lock_y.setChecked(True)
        self.chk_lock_y.toggled.connect(self.toggle_y_lock)
        y_opts_layout.addWidget(self.chk_auto_autoscale)
        y_opts_layout.addWidget(self.chk_lock_y)

        row_thresh = QHBoxLayout()
        self.lbl_active_points = QLabel("Max Visible Pts: --")
        self.lbl_active_points.setStyleSheet("font-size: 9pt; color: #888; font-weight: bold;")
        self.lbl_active_points.setWordWrap(True)
        row_thresh.addWidget(self.lbl_active_points)

        row_thresh.addWidget(QLabel("1:1 Thresh:"))
        self.spin_plot_thresh = QSpinBox()
        self.spin_plot_thresh.setRange(1000, 100000)
        self.spin_plot_thresh.setSingleStep(1000)
        self.spin_plot_thresh.setValue(10000)
        self.spin_plot_thresh.setToolTip("Max points drawn 1:1 before peak-downsampling activates.")
        self.spin_plot_thresh.valueChanged.connect(self.refresh_plot_data)
        row_thresh.addWidget(self.spin_plot_thresh)

        view_layout.addLayout(btn_layout)
        view_layout.addLayout(y_opts_layout)
        view_layout.addLayout(row_thresh)
        view_group.setLayout(view_layout)
        cmd_layout.addWidget(view_group)

        dsp_group = QGroupBox("Global Signal Smoothing")
        dsp_layout = QVBoxLayout()

        self.combo_filter = QComboBox()
        self.combo_filter.addItems(["None", "Moving Average", "Gaussian"])
        self.combo_filter.currentIndexChanged.connect(self._process_and_plot)

        self.spin_filter_len = QSpinBox()
        self.spin_filter_len.setRange(3, 999)
        self.spin_filter_len.setSingleStep(2)
        self.spin_filter_len.setValue(5)
        self.spin_filter_len.valueChanged.connect(self._on_filter_len_changed)

        dsp_layout.addWidget(self.combo_filter)
        dsp_layout.addWidget(QLabel("Filter Length (bins):"))
        dsp_layout.addWidget(self.spin_filter_len)
        dsp_group.setLayout(dsp_layout)
        cmd_layout.addWidget(dsp_group)

        nf_group = QGroupBox("Global Noise Floor")
        nf_layout = QVBoxLayout()

        self.combo_nf_method = QComboBox()
        self.combo_nf_method.addItems(["None", "Sliding Average", "Sliding Median", "Reference Signal"])
        self.combo_nf_method.currentIndexChanged.connect(self._on_nf_method_changed)

        self.lbl_nf_window = QLabel("Window Size:")
        self.spin_nf_len = QDoubleSpinBox()
        self.spin_nf_len.setRange(0.5, 999.0)
        self.spin_nf_len.setSingleStep(0.5)
        self.spin_nf_len.setValue(10.0)
        self.spin_nf_len.setSuffix(" MHz")
        self.spin_nf_len.valueChanged.connect(self._process_and_plot)

        self.lbl_nf_ref_slot = QLabel("Reference Slot:")
        self.combo_nf_ref_slot = QComboBox()
        self.combo_nf_ref_slot.currentIndexChanged.connect(self._process_and_plot)

        nf_row_layout = QHBoxLayout()
        self.chk_show_nf = QCheckBox("Show Baselines")
        self.chk_show_nf.toggled.connect(self._on_nf_checkbox_changed)
        self.btn_nf_color = QPushButton("Color")
        self.btn_nf_color.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_nf_color.clicked.connect(self.choose_nf_color)
        nf_row_layout.addWidget(self.chk_show_nf)
        nf_row_layout.addWidget(self.btn_nf_color)

        db3_row_layout = QHBoxLayout()
        self.chk_show_3db = QCheckBox("Show Offsets")
        self.chk_show_3db.toggled.connect(self._on_nf_checkbox_changed)
        self.spin_nf_offset = QDoubleSpinBox()
        self.spin_nf_offset.setRange(0.0, 100.0)
        self.spin_nf_offset.setValue(3.0)
        self.spin_nf_offset.valueChanged.connect(self._process_and_plot)
        self.btn_3db_color = QPushButton("Color")
        self.btn_3db_color.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_3db_color.clicked.connect(self.choose_3db_color)
        db3_row_layout.addWidget(self.chk_show_3db)
        db3_row_layout.addWidget(self.spin_nf_offset)
        db3_row_layout.addWidget(self.btn_3db_color)

        nf_layout.addWidget(self.combo_nf_method)
        nf_layout.addWidget(self.lbl_nf_window)
        nf_layout.addWidget(self.spin_nf_len)
        nf_layout.addWidget(self.lbl_nf_ref_slot)
        nf_layout.addWidget(self.combo_nf_ref_slot)
        nf_layout.addLayout(nf_row_layout)
        nf_layout.addLayout(db3_row_layout)
        nf_group.setLayout(nf_layout)
        cmd_layout.addWidget(nf_group)

        self.lbl_nf_window.setVisible(False)
        self.spin_nf_len.setVisible(False)
        self.lbl_nf_ref_slot.setVisible(False)
        self.combo_nf_ref_slot.setVisible(False)

        peak_group = QGroupBox("Global Signal Analysis (Active Plots)")
        peak_layout = QVBoxLayout()

        peak_row = QHBoxLayout()
        self.chk_enable_peaks = QCheckBox("Detect Peaks")
        self.chk_enable_peaks.toggled.connect(self._process_and_plot)

        self.btn_view_active_peaks = QPushButton("Active Peaks")
        self.btn_view_active_peaks.clicked.connect(self.active_peak_dialog.show)

        peak_row.addWidget(self.chk_enable_peaks)
        peak_row.addWidget(self.btn_view_active_peaks)

        self.spin_peak_prom = QDoubleSpinBox()
        self.spin_peak_prom.setRange(0.1, 100.0)
        self.spin_peak_prom.setValue(3.0)
        self.spin_peak_prom.valueChanged.connect(self._process_and_plot)

        self.spin_peak_dist = QSpinBox()
        self.spin_peak_dist.setRange(1, 10000)
        self.spin_peak_dist.setValue(10)
        self.spin_peak_dist.setSuffix(" bins")
        self.spin_peak_dist.valueChanged.connect(self._process_and_plot)

        self.spin_peak_width = QSpinBox()
        self.spin_peak_width.setRange(1, 1000)
        self.spin_peak_width.setValue(3)
        self.spin_peak_width.setSuffix(" bins")
        self.spin_peak_width.valueChanged.connect(self._process_and_plot)

        peak_layout.addLayout(peak_row)
        peak_layout.addWidget(QLabel("Prominence (dB):"))
        peak_layout.addWidget(self.spin_peak_prom)
        peak_layout.addWidget(QLabel("Min Distance (Separation):"))
        peak_layout.addWidget(self.spin_peak_dist)
        peak_layout.addWidget(QLabel("Min Width (Reject noise spikes):"))
        peak_layout.addWidget(self.spin_peak_width)
        peak_group.setLayout(peak_layout)
        cmd_layout.addWidget(peak_group)

        bulk_group = QGroupBox("Headless Bulk Import")
        bulk_layout = QVBoxLayout()

        bulk_btn_row = QHBoxLayout()
        self.btn_bulk_files = QPushButton("Add Files")
        self.btn_bulk_files.clicked.connect(self.add_bulk_files)

        self.btn_bulk_dir = QPushButton("Add Directory")
        self.btn_bulk_dir.clicked.connect(self.add_bulk_dir)

        self.btn_bulk_clear = QPushButton("Clear Bulk")
        self.btn_bulk_clear.setStyleSheet("color: #FF3333;")
        self.btn_bulk_clear.clicked.connect(self.clear_bulk_data)

        bulk_btn_row.addWidget(self.btn_bulk_files)
        bulk_btn_row.addWidget(self.btn_bulk_dir)
        bulk_btn_row.addWidget(self.btn_bulk_clear)

        bulk_view_row = QHBoxLayout()
        self.btn_view_bulk_peaks = QPushButton("Bulk Peaks")
        self.btn_view_bulk_peaks.clicked.connect(self.bulk_peak_dialog.show)

        bulk_view_row.addWidget(self.btn_view_bulk_peaks)

        self.lbl_bulk_status = QLabel("0 bulk files processed.")
        self.lbl_bulk_status.setStyleSheet("color: #888; font-style: italic;")

        bulk_layout.addWidget(QLabel("Applies current DSP settings above directly to disk data."))
        bulk_layout.addLayout(bulk_btn_row)
        bulk_layout.addLayout(bulk_view_row)
        bulk_layout.addWidget(self.lbl_bulk_status)
        bulk_group.setLayout(bulk_layout)
        cmd_layout.addWidget(bulk_group)

        scroll_area.setWidget(scroll_content)

        # Combine visualization and sidebar in a user-resizable horizontal splitter
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(viz_container)
        self.main_splitter.addWidget(scroll_area)
        self.main_splitter.setStretchFactor(0, VIZ_PANEL_STRETCH)
        self.main_splitter.setStretchFactor(1, SIDEBAR_PANEL_STRETCH)
        main_layout.addWidget(self.main_splitter)

    def _add_signal_slot(self):
        c_idx = (self.slot_counter - 1) % len(self.color_palette)
        color = QColor(self.color_palette[c_idx])

        widget = SignalSlotWidget(self.slot_counter, color)
        widget.data_changed.connect(self._on_slot_data_changed)
        widget.style_changed.connect(self._apply_styles)
        widget.visibility_changed.connect(self._on_slot_visibility_changed)
        widget.remove_requested.connect(self._remove_signal_slot)

        idx = self.sources_layout.count() - 1
        self.sources_layout.insertWidget(idx, widget)

        fg = 'w' if self.is_dark_mode else 'k'
        slot_data = {
            'ui': widget,
            'curve': self.plot_widget.plot(dynamicRangeLimit=None),
            'minimap_curve': self.minimap_widget.plot(
                pen=pg.mkPen(color=fg, width=1, style=Qt.PenStyle.SolidLine),
                dynamicRangeLimit=None
            ),
            'nf_curve': self.plot_widget.plot(dynamicRangeLimit=None),
            'nf_3db_curve': self.plot_widget.plot(dynamicRangeLimit=None),
            'peak_scatter': pg.ScatterPlotItem(size=12, pen=pg.mkPen(None), symbol='t', hoverable=True, hoverSize=16),
            'detected_peaks': [],
        }

        self.plot_widget.addItem(slot_data['peak_scatter'])
        self.signal_slots.append(slot_data)
        self.slot_counter += 1
        self._refresh_ref_slot_combo()
        self._apply_styles()

    def _remove_signal_slot(self, widget):
        for slot in self.signal_slots:
            if slot['ui'] == widget:
                self.plot_widget.removeItem(slot['curve'])
                self.plot_widget.removeItem(slot['nf_curve'])
                self.plot_widget.removeItem(slot['nf_3db_curve'])
                self.plot_widget.removeItem(slot['peak_scatter'])
                self.minimap_widget.removeItem(slot['minimap_curve'])

                self.sources_layout.removeWidget(widget)
                widget.deleteLater()

                self.signal_slots.remove(slot)
                break
        self._refresh_ref_slot_combo()
        self._process_and_plot()

    def _on_slot_data_changed(self):
        self._refresh_ref_slot_combo()
        self._process_and_plot()
        self.autoscale_x()

    def _refresh_ref_slot_combo(self):
        prev_ui = self.combo_nf_ref_slot.currentData()
        self.combo_nf_ref_slot.blockSignals(True)
        self.combo_nf_ref_slot.clear()

        first_loaded_idx = -1
        restored_idx = -1
        for i, slot in enumerate(self.signal_slots):
            ui = slot['ui']
            if ui.parsed_data is not None:
                label = f"Slot {ui.slot_id}: {ui.lbl_filename.text()}"
                if first_loaded_idx == -1:
                    first_loaded_idx = i
            else:
                label = ui.lbl_filename.text()
            self.combo_nf_ref_slot.addItem(label, ui)
            if ui is prev_ui:
                restored_idx = i

        if restored_idx != -1 and (
            self.signal_slots[restored_idx]['ui'].parsed_data is not None or first_loaded_idx == -1
        ):
            self.combo_nf_ref_slot.setCurrentIndex(restored_idx)
        elif first_loaded_idx != -1:
            self.combo_nf_ref_slot.setCurrentIndex(first_loaded_idx)
        elif self.combo_nf_ref_slot.count() > 0:
            self.combo_nf_ref_slot.setCurrentIndex(0)

        self.combo_nf_ref_slot.blockSignals(False)

    def _get_selected_ref_slot(self):
        ref_ui = self.combo_nf_ref_slot.currentData()
        for slot in self.signal_slots:
            if slot['ui'] is ref_ui and slot['ui'].parsed_data is not None:
                return slot
        return None

    @staticmethod
    def _align_reference_nf(target_x: np.ndarray, ref_x: np.ndarray, ref_filt_db: np.ndarray) -> np.ndarray:
        if (
            len(target_x) == len(ref_x)
            and len(target_x) > 0
            and target_x[0] == ref_x[0]
            and target_x[-1] == ref_x[-1]
        ):
            return ref_filt_db
        return np.interp(target_x, ref_x, ref_filt_db, left=np.inf, right=np.inf)

    @staticmethod
    def _apply_smoothing(raw_db: np.ndarray, filter_type: str, filter_len: int) -> np.ndarray:
        if filter_type == "None" or filter_len < 3:
            return raw_db
        if filter_type == "Moving Average":
            return SpectrumFilters.apply_moving_average(raw_db, filter_len)
        if filter_type == "Gaussian":
            return SpectrumFilters.apply_gaussian(raw_db, filter_len)
        return raw_db

    def _on_nf_method_changed(self):
        nf_method = self.combo_nf_method.currentText()
        is_sliding = nf_method in ("Sliding Average", "Sliding Median")
        is_ref = (nf_method == "Reference Signal")

        self.lbl_nf_window.setVisible(is_sliding)
        self.spin_nf_len.setVisible(is_sliding)
        self.lbl_nf_ref_slot.setVisible(is_ref)
        self.combo_nf_ref_slot.setVisible(is_ref)

        self._process_and_plot()

    def _update_slot_visibility(self):
        nf_method = self.combo_nf_method.currentText()
        is_sliding = nf_method in ("Sliding Average", "Sliding Median")
        is_ref = (nf_method == "Reference Signal")
        show_nf = self.chk_show_nf.isChecked()
        show_3db = self.chk_show_3db.isChecked()
        show_peaks = self.chk_enable_peaks.isChecked()

        ref_slot = self._get_selected_ref_slot() if is_ref else None
        self.ref_nf_curve.setVisible(is_ref and ref_slot is not None and show_nf)
        self.ref_nf_3db_curve.setVisible(is_ref and ref_slot is not None and show_3db)

        for slot in self.signal_slots:
            vis = slot['ui'].is_visible
            slot['curve'].setVisible(vis)
            slot['minimap_curve'].setVisible(vis)
            slot['nf_curve'].setVisible(vis and is_sliding and show_nf)
            slot['nf_3db_curve'].setVisible(vis and is_sliding and show_3db)
            slot['peak_scatter'].setVisible(vis and show_peaks)

    def _refresh_active_peaks_table(self):
        active_peaks_table = []
        if self.chk_enable_peaks.isChecked():
            for slot in self.signal_slots:
                ui = slot['ui']
                if ui.parsed_data and ui.is_visible:
                    active_peaks_table.extend(slot.get('detected_peaks', []))

        self.active_peak_dialog.update_data(active_peaks_table)
        self.btn_view_active_peaks.setText(f"Active Peaks ({len(active_peaks_table)})")

    def _on_slot_visibility_changed(self):
        self._update_slot_visibility()
        self._refresh_active_peaks_table()
        self.refresh_plot_data()

    def add_bulk_files(self):
        filepaths, _ = QFileDialog.getOpenFileNames(self, "Select Scan Files", "", "Data Files (*.dat)")
        if filepaths:
            self._process_headless_files(filepaths)

    def add_bulk_dir(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Select Directory containing .dat files")
        if dir_path:
            filepaths = [os.path.join(dir_path, f) for f in os.listdir(dir_path) if f.endswith('.dat')]
            self._process_headless_files(filepaths)

    def clear_bulk_data(self):
        self.bulk_peaks = []
        self.bulk_file_count = 0
        self.lbl_bulk_status.setText("0 bulk files processed.")
        self.btn_view_bulk_peaks.setText("Bulk Peaks")
        self.bulk_peak_dialog.update_data([])

    def _process_headless_files(self, filepaths):
        if not filepaths:
            return

        filter_type = self.combo_filter.currentText()
        filter_len = self.spin_filter_len.value()
        nf_method = self.combo_nf_method.currentText()
        nf_mhz = self.spin_nf_len.value()
        nf_offset = self.spin_nf_offset.value()

        prom = self.spin_peak_prom.value()
        dist = self.spin_peak_dist.value()
        wid = self.spin_peak_width.value()

        progress = QProgressDialog("Processing bulk files.", "Cancel", 0, len(filepaths), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        new_peaks = []
        valid_processed = 0

        ref_x = None
        ref_filt_db = None
        if nf_method == "Reference Signal":
            ref_slot = self._get_selected_ref_slot()
            if ref_slot is not None:
                ref_x = ref_slot['ui'].x_axis
                ref_filt_db = self._apply_smoothing(
                    ref_slot['ui'].parsed_data.data_db, filter_type, filter_len
                )

        for i, fpath in enumerate(filepaths):
            if progress.wasCanceled():
                break
            progress.setValue(i)

            data = DatFileParser.parse(fpath)
            if not data or len(data.data_db) == 0:
                continue

            valid_processed += 1
            raw_db = data.data_db
            x_axis = np.linspace(data.start_freq_mhz, data.stop_freq_mhz, len(raw_db), endpoint=False)

            # Smoothing
            filt_db = self._apply_smoothing(raw_db, filter_type, filter_len)

            # Noise Floor
            nf_db = None
            if nf_method == "Reference Signal":
                if ref_filt_db is not None:
                    nf_db = self._align_reference_nf(x_axis, ref_x, ref_filt_db)
            elif nf_method != "None":
                bin_hz = data.bin_width_hz if data.bin_width_hz > 0 else 10000
                nf_len = int((nf_mhz * 1_000_000) / bin_hz)
                if nf_len % 2 == 0:
                    nf_len += 1
                nf_len = max(3, nf_len)

                if nf_method == "Sliding Average":
                    nf_db = SpectrumFilters.apply_moving_average(filt_db, nf_len)
                elif nf_method == "Sliding Median":
                    nf_db = SpectrumFilters.apply_sliding_median(filt_db, nf_len)

            # Peak Detection
            thresh = (nf_db + nf_offset) if nf_db is not None else None

            peaks, props = SpectrumFilters.find_spectrum_peaks(
                filt_db,
                height_thresh=thresh,
                prominence=prom,
                distance=dist,
                width=wid
            )

            if len(peaks) > 0:
                px = x_axis[peaks]
                py = filt_db[peaks]
                prominences = props.get('prominences', np.zeros_like(px))
                widths_bins = props.get('widths', np.zeros_like(px))

                fname = os.path.basename(fpath)
                for j in range(len(peaks)):
                    new_peaks.append({
                        'source': fname,
                        'freq': px[j],
                        'power': py[j],
                        'prominence': prominences[j],
                        'width_khz': widths_bins[j] * (data.bin_width_hz / 1000.0)
                    })

        progress.setValue(len(filepaths))

        # Append to static pool
        self.bulk_peaks.extend(new_peaks)
        self.bulk_file_count += valid_processed
        self.lbl_bulk_status.setText(f"{self.bulk_file_count} bulk files processed.")

        # Update
        self.bulk_peak_dialog.update_data(self.bulk_peaks)
        self.btn_view_bulk_peaks.setText(f"Bulk Peaks ({len(self.bulk_peaks)})")

    def _on_filter_len_changed(self, val):
        if val % 2 == 0:
            self.spin_filter_len.blockSignals(True)
            self.spin_filter_len.setValue(val + 1)
            self.spin_filter_len.blockSignals(False)
        self._process_and_plot()

    def _on_nf_checkbox_changed(self, checked=None):
        self._update_slot_visibility()

    def _process_and_plot(self):
        filter_type = self.combo_filter.currentText()
        filter_len = self.spin_filter_len.value()

        nf_method = self.combo_nf_method.currentText()
        nf_mhz = self.spin_nf_len.value()
        nf_offset = self.spin_nf_offset.value()

        pen_nf = pg.mkPen(color=self.nf_color, width=2, style=Qt.PenStyle.DashLine)
        pen_3db = pg.mkPen(color=self.nf_3db_color, width=2, style=Qt.PenStyle.DashLine)

        # Pass 1: Smooth all loaded slots and update minimap curves
        for slot in self.signal_slots:
            ui = slot['ui']
            if not ui.parsed_data:
                slot['filtered_data_db'] = None
                slot['nf_data_db'] = None
                slot['detected_peaks'] = []
                slot['peak_scatter'].clear()
                continue

            filt_db = self._apply_smoothing(ui.parsed_data.data_db, filter_type, filter_len)
            slot['filtered_data_db'] = filt_db

            if len(filt_db) > 0:
                mini_x, mini_y, _, _, _ = downsample_peak(ui.x_axis, filt_db, MINIMAP_MAX_POINTS)
                slot['minimap_curve'].setData(mini_x, mini_y)

            ui.noise_floor = float(np.min(filt_db))

        ref_slot = self._get_selected_ref_slot() if nf_method == "Reference Signal" else None
        if nf_method == "Reference Signal" and ref_slot is not None:
            self.ref_nf_curve.setPen(pen_nf)
            self.ref_nf_3db_curve.setPen(pen_3db)

        # Pass 2: Compute noise floors and detect peaks using freshly smoothed signals
        for slot in self.signal_slots:
            ui = slot['ui']
            if not ui.parsed_data:
                continue

            filt_db = slot['filtered_data_db']
            x_axis = ui.x_axis

            nf_db = None
            if nf_method == "Reference Signal":
                if ref_slot is not None and ref_slot.get('filtered_data_db') is not None:
                    nf_db = self._align_reference_nf(x_axis, ref_slot['ui'].x_axis, ref_slot['filtered_data_db'])
            elif nf_method != "None":
                bin_hz = ui.parsed_data.bin_width_hz if ui.parsed_data.bin_width_hz > 0 else 10000
                nf_len = int((nf_mhz * 1_000_000) / bin_hz)
                if nf_len % 2 == 0:
                    nf_len += 1
                nf_len = max(3, nf_len)

                if nf_method == "Sliding Average":
                    nf_db = SpectrumFilters.apply_moving_average(filt_db, nf_len)
                elif nf_method == "Sliding Median":
                    nf_db = SpectrumFilters.apply_sliding_median(filt_db, nf_len)

                slot['nf_curve'].setPen(pen_nf)
                slot['nf_3db_curve'].setPen(pen_3db)

            slot['nf_data_db'] = nf_db

            slot_peaks = []
            if self.chk_enable_peaks.isChecked():
                thresh = (nf_db + nf_offset) if nf_db is not None else None

                prom = self.spin_peak_prom.value()
                dist = self.spin_peak_dist.value()
                wid = self.spin_peak_width.value()

                peaks, props = SpectrumFilters.find_spectrum_peaks(
                    filt_db,
                    height_thresh=thresh,
                    prominence=prom,
                    distance=dist,
                    width=wid
                )

                if len(peaks) > 0:
                    px = x_axis[peaks]
                    py = filt_db[peaks]
                    slot['peak_scatter'].setData(px, py)

                    for i in range(len(peaks)):
                        slot_peaks.append({
                            'source': ui.lbl_filename.text(),
                            'freq': px[i],
                            'power': py[i],
                            'prominence': props.get('prominences', [0] * len(px))[i],
                            'width_khz': props.get('widths', [0] * len(px))[i] * (ui.parsed_data.bin_width_hz / 1000.0)
                        })
                else:
                    slot['peak_scatter'].clear()
            else:
                slot['peak_scatter'].clear()

            slot['detected_peaks'] = slot_peaks

        self._update_slot_visibility()
        self._refresh_active_peaks_table()
        self._apply_styles()

    def _apply_styles(self):
        for slot in self.signal_slots:
            ui = slot['ui']

            pen_color = QColor(ui.color)
            pen_color.setAlpha(ui.opacity)
            slot['curve'].setPen(pg.mkPen(color=pen_color, width=2))

            slot['curve'].setFillLevel(ui.noise_floor - 5.0)

            peak_brush = QColor(ui.color)
            peak_brush.setAlpha(ui.opacity)
            slot['peak_scatter'].setBrush(pg.mkBrush(peak_brush))

        # Trigger refresh to apply the brush dynamically based on current zoom level
        self.refresh_plot_data()

    def autoscale_x(self):
        min_x, max_x = None, None
        for slot in self.signal_slots:
            if slot['ui'].parsed_data and slot['ui'].is_visible:
                d = slot['ui'].parsed_data
                min_x = d.start_freq_mhz if min_x is None else min(min_x, d.start_freq_mhz)
                max_x = d.stop_freq_mhz if max_x is None else max(max_x, d.stop_freq_mhz)

        if min_x is None and self.combo_nf_method.currentText() == "Reference Signal":
            if self.chk_show_nf.isChecked() or self.chk_show_3db.isChecked():
                ref_slot = self._get_selected_ref_slot()
                if ref_slot is not None:
                    d = ref_slot['ui'].parsed_data
                    min_x, max_x = d.start_freq_mhz, d.stop_freq_mhz

        if min_x is not None and max_x is not None:
            min_f = float(min_x)
            max_f = float(max_x)
            self._last_x_range = (min_f, max_f)

            self.region.blockSignals(True)
            self.region.setBounds([min_f, max_f])
            self.region.setRegion([min_f, max_f])
            self.region.blockSignals(False)

            self.plot_widget.blockSignals(True)
            self.plot_widget.setXRange(min_f, max_f, padding=0)
            self.plot_widget.blockSignals(False)

            self.refresh_plot_data()
            if self.chk_auto_autoscale.isChecked():
                self.autoscale_y()

    def autoscale_y(self):
        x_min, x_max = self.plot_widget.viewRange()[0]
        y_min, y_max = None, None

        for slot in self.signal_slots:
            ui = slot['ui']
            if not ui.parsed_data or ui.x_axis is None or not ui.is_visible:
                continue

            filt_db = slot.get('filtered_data_db')
            if filt_db is None:
                continue

            mask = (ui.x_axis >= x_min) & (ui.x_axis <= x_max)
            vis = filt_db[mask]

            if len(vis) > 0:
                y_min = float(np.min(vis)) if y_min is None else min(y_min, float(np.min(vis)))
                y_max = float(np.max(vis)) if y_max is None else max(y_max, float(np.max(vis)))

        if y_min is None and self.combo_nf_method.currentText() == "Reference Signal":
            if self.chk_show_nf.isChecked() or self.chk_show_3db.isChecked():
                ref_slot = self._get_selected_ref_slot()
                if ref_slot is not None and ref_slot.get('filtered_data_db') is not None:
                    ref_x = ref_slot['ui'].x_axis
                    ref_y = ref_slot['filtered_data_db']
                    mask = (ref_x >= x_min) & (ref_x <= x_max)
                    vis = ref_y[mask]
                    if len(vis) > 0:
                        y_min = float(np.min(vis))
                        y_max = float(np.max(vis))

        if y_min is not None and y_max is not None:
            self.plot_widget.setYRange(y_min - 3, y_max + 5, padding=0)

    def toggle_y_lock(self, checked: bool):
        self.plot_widget.setMouseEnabled(x=True, y=not checked)

    def manual_y_zoom_in(self):
        self.chk_auto_autoscale.setChecked(False)
        y_min, y_max = self.plot_widget.viewRange()[1]
        span = y_max - y_min
        delta = span * 0.15
        self.plot_widget.setYRange(y_min + (delta / 2.0), y_max - (delta / 2.0), padding=0)

    def manual_y_zoom_out(self):
        self.chk_auto_autoscale.setChecked(False)
        y_min, y_max = self.plot_widget.viewRange()[1]
        span = y_max - y_min
        delta = span * 0.15
        self.plot_widget.setYRange(y_min - (delta / 2.0), y_max + (delta / 2.0), padding=0)

    def on_region_changed(self, region):
        rgn = region.getRegion()
        self._last_x_range = (float(rgn[0]), float(rgn[1]))
        self.plot_widget.blockSignals(True)
        self.plot_widget.setXRange(*rgn, padding=0)
        self.plot_widget.blockSignals(False)
        self.update_timer.start(DEBOUNCE_MS)

    def on_range_changed(self, window, viewRange):
        rgn = viewRange[0]
        if self._last_x_range is not None and np.allclose(rgn, self._last_x_range, rtol=0.0, atol=1e-12):
            return
        self._last_x_range = (float(rgn[0]), float(rgn[1]))
        self.region.blockSignals(True)
        self.region.setRegion(rgn)
        self.region.blockSignals(False)
        self.update_timer.start(DEBOUNCE_MS)

    def refresh_plot_data(self):
        if getattr(self, 'chk_auto_autoscale', None) and self.chk_auto_autoscale.isChecked():
            self.autoscale_y()

        view_range = self.plot_widget.viewRange()[0]
        min_f, max_f = view_range[0], view_range[1]

        pad_f = (max_f - min_f) * VIEW_BUFFER_RATIO
        min_f_padded = min_f - pad_f
        max_f_padded = max_f + pad_f

        max_points_visible = 0
        thresh = self.spin_plot_thresh.value()
        nf_offset = self.spin_nf_offset.value()
        nf_method = self.combo_nf_method.currentText()
        is_sliding_nf = nf_method in ("Sliding Average", "Sliding Median")

        for slot in self.signal_slots:
            ui = slot['ui']
            if not ui.parsed_data or ui.x_axis is None or not ui.is_visible:
                continue

            filt_db = slot.get('filtered_data_db')
            if filt_db is None:
                continue

            i_start = np.searchsorted(ui.x_axis, min_f_padded, side='left')
            i_stop = np.searchsorted(ui.x_axis, max_f_padded, side='right')

            i_start = max(0, i_start)
            i_stop = min(len(ui.x_axis), i_stop)

            if i_stop <= i_start:
                slot['curve'].setData([], [])
                slot['nf_curve'].setData([], [])
                slot['nf_3db_curve'].setData([], [])
                continue

            view_x = ui.x_axis[i_start:i_stop]
            view_y = filt_db[i_start:i_stop]

            num_points = len(view_x)
            max_points_visible = max(max_points_visible, num_points)

            dx, dy, ds, stx, n = downsample_peak(view_x, view_y, thresh)

            if num_points > thresh and ds > 1:
                slot['curve'].setBrush(None)
            else:
                fill = QColor(ui.color)
                fill.setAlpha(int(ui.opacity * 0.3))
                slot['curve'].setBrush(fill)

            slot['curve'].setData(dx, dy)

            nf_db = slot.get('nf_data_db')
            if is_sliding_nf and nf_db is not None:
                view_nf = nf_db[i_start:i_stop]
                if ds > 1:
                    nf_x = dx[0::2]
                    nf_y = view_nf[stx : n * ds : ds]
                else:
                    nf_x = view_x
                    nf_y = view_nf
                slot['nf_curve'].setData(nf_x, nf_y)
                slot['nf_3db_curve'].setData(nf_x, nf_y + nf_offset)

        if nf_method == "Reference Signal":
            ref_slot = self._get_selected_ref_slot()
            if ref_slot is not None and ref_slot.get('filtered_data_db') is not None:
                ref_x = ref_slot['ui'].x_axis
                ref_y = ref_slot['filtered_data_db']
                i_start = max(0, np.searchsorted(ref_x, min_f_padded, side='left'))
                i_stop = min(len(ref_x), np.searchsorted(ref_x, max_f_padded, side='right'))
                if i_stop > i_start:
                    rx, ry, _, _, _ = downsample_peak(ref_x[i_start:i_stop], ref_y[i_start:i_stop], thresh)
                    self.ref_nf_curve.setData(rx, ry)
                    self.ref_nf_3db_curve.setData(rx, ry + nf_offset)
                else:
                    self.ref_nf_curve.setData([], [])
                    self.ref_nf_3db_curve.setData([], [])
            else:
                self.ref_nf_curve.setData([], [])
                self.ref_nf_3db_curve.setData([], [])
        else:
            self.ref_nf_curve.setData([], [])
            self.ref_nf_3db_curve.setData([], [])

        if max_points_visible > thresh:
            self.lbl_active_points.setText(f"Max Visible Pts: {max_points_visible:,}  [Downsampled]")
        else:
            self.lbl_active_points.setText(f"Max Visible Pts: {max_points_visible:,}  [1:1]")

    def choose_nf_color(self):
        c = QColorDialog.getColor(self.nf_color, self, "Base Noise Floor Color")
        if c.isValid():
            self.nf_color = c
            self._process_and_plot()

    def choose_3db_color(self):
        c = QColorDialog.getColor(self.nf_3db_color, self, "Offset Threshold Color")
        if c.isValid():
            self.nf_3db_color = c
            self._process_and_plot()

    def update_theme(self, is_dark: bool):
        self.is_dark_mode = is_dark
        bg = DARK_PLOT_BG if is_dark else LIGHT_PLOT_BG
        fg = 'w' if is_dark else 'k'
        grid_color = DARK_GRID_COLOR if is_dark else LIGHT_GRID_COLOR

        self.plot_widget.setBackground(bg)
        self.minimap_widget.setBackground(bg)

        for plot in [self.plot_widget, self.minimap_widget]:
            plot.getAxis('bottom').setPen(fg)
            plot.getAxis('left').setPen(fg)
            plot.getAxis('bottom').setTextPen(fg)
            plot.getAxis('left').setTextPen(fg)

        apply_opaque_grid(self.plot_widget, grid_color)
        style_y_zoom_buttons(self.btn_y_in, self.btn_y_out, is_dark)

        for slot in self.signal_slots:
            slot['minimap_curve'].setPen(pg.mkPen(color=fg, width=1, style=Qt.PenStyle.SolidLine))
