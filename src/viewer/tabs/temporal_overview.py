import os
from typing import List, Optional, Tuple
import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QLabel, QFileDialog, QGroupBox,
                             QMessageBox, QComboBox, QSpinBox,
                             QDialog, QScrollArea, QFrame, QProgressDialog,
                             QSizePolicy, QSplitter, QInputDialog)
from PyQt6.QtCore import Qt, QRectF, QTimer

from viewer.data_parser import DatFileParser, DatHeader
from viewer.dsp_utils import SpectrumFilters
from viewer.plot_utils import (DARK_PLOT_BG, DARK_GRID_COLOR, LIGHT_PLOT_BG,
                               LIGHT_GRID_COLOR, apply_opaque_grid)

VIZ_PANEL_STRETCH = 1
SIDEBAR_PANEL_STRETCH = 0
MAX_FREQ_COLS = 8192
ZOOM_DEBOUNCE_MS = 150


def _pooled_cols(length: int, max_cols: int = MAX_FREQ_COLS) -> int:
    if length <= max_cols:
        return length
    ds = (length + max_cols - 1) // max_cols
    n_full = length // ds
    rem = length - n_full * ds
    return n_full + (1 if rem else 0)


def _max_pool_1d(arr: np.ndarray, max_cols: int = MAX_FREQ_COLS) -> np.ndarray:
    total = len(arr)
    if total <= max_cols:
        return arr.astype(np.float32, copy=True)
    ds = (total + max_cols - 1) // max_cols
    n_full = total // ds
    rem = total - n_full * ds
    out = np.empty(n_full + (1 if rem else 0), dtype=np.float32)
    out[:n_full] = arr[:n_full * ds].reshape(n_full, ds).max(axis=1)
    if rem:
        out[n_full] = arr[n_full * ds:].max()
    return out


class SpectrogramViewBox(pg.ViewBox):
    """ViewBox defaulting to rubber-band box zoom with middle-drag pan and micro-drag guard."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('enableMenu', False)
        super().__init__(*args, **kwargs)
        self.setMouseMode(pg.ViewBox.RectMode)
        self.rbScaleBox.setPen(pg.mkPen((255, 255, 255, 230), width=2, style=Qt.PenStyle.DashLine))
        self.rbScaleBox.setBrush(pg.mkBrush(0, 180, 255, 55))

    def mouseDragEvent(self, ev, axis=None):
        if axis is None and self.state['mouseMode'] == pg.ViewBox.RectMode:
            if ev.button() == Qt.MouseButton.MiddleButton:
                prev_mode = self.state['mouseMode']
                self.state['mouseMode'] = pg.ViewBox.PanMode
                try:
                    super().mouseDragEvent(ev, axis=axis)
                finally:
                    self.state['mouseMode'] = prev_mode
                return

            if ev.button() == Qt.MouseButton.LeftButton and ev.isFinish():
                down_pos = ev.buttonDownScreenPos(ev.button())
                cur_pos = ev.screenPos()
                if abs(cur_pos.x() - down_pos.x()) < 6 or abs(cur_pos.y() - down_pos.y()) < 6:
                    self.rbScaleBox.hide()
                    ev.accept()
                    return

        super().mouseDragEvent(ev, axis=axis)


class FilterTuningDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tune DSP Smoothing")
        self.resize(800, 500)

        self.current_data_db = None
        self.current_x_axis = None

        self.applied_filter_type = "None"
        self.applied_filter_len = 5

        layout = QVBoxLayout(self)

        # Plot
        self.plot_widget = pg.PlotWidget(title="Preview Smoothing Filter")
        self.plot_widget.setBackground(DARK_PLOT_BG)
        self.plot_widget.setLabel('bottom', 'Frequency', units='MHz')
        self.plot_widget.setLabel('left', 'Power', units='dB')
        self.plot_widget.setClipToView(True)
        self.plot_widget.setDownsampling(auto=True, mode='peak')
        apply_opaque_grid(self.plot_widget, DARK_GRID_COLOR)
        self.curve = self.plot_widget.plot(pen='g', dynamicRangeLimit=None)
        layout.addWidget(self.plot_widget, stretch=1)

        # Controls
        ctrl_layout = QHBoxLayout()

        self.btn_load = QPushButton("Load Sample .dat")
        self.btn_load.clicked.connect(self.load_sample)

        self.combo_filter = QComboBox()
        self.combo_filter.addItems(["None", "Moving Average", "Gaussian"])
        self.combo_filter.currentIndexChanged.connect(self.update_plot)

        self.spin_filter_len = QSpinBox()
        self.spin_filter_len.setRange(3, 999)
        self.spin_filter_len.setSingleStep(2)
        self.spin_filter_len.setValue(5)
        self.spin_filter_len.valueChanged.connect(self._on_filter_len_changed)

        self.btn_apply = QPushButton("Apply to Spectrogram")
        self.btn_apply.setStyleSheet("background-color: #4CAF50; color: white; font-weight: bold;")
        self.btn_apply.clicked.connect(self.accept_settings)

        ctrl_layout.addWidget(self.btn_load)
        ctrl_layout.addWidget(QLabel("Filter Type:"))
        ctrl_layout.addWidget(self.combo_filter)
        ctrl_layout.addWidget(QLabel("Length:"))
        ctrl_layout.addWidget(self.spin_filter_len)
        ctrl_layout.addStretch()
        ctrl_layout.addWidget(self.btn_apply)

        layout.addLayout(ctrl_layout)

    def load_sample(self):
        fpath, _ = QFileDialog.getOpenFileName(self, "Open Sample File", "", "Data Files (*.dat)")
        if not fpath:
            return

        data = DatFileParser.parse(fpath)
        if data:
            self.current_data_db = data.data_db
            self.current_x_axis = np.linspace(data.start_freq_mhz, data.stop_freq_mhz, len(data.data_db), endpoint=False)
            self.update_plot()
            self.plot_widget.autoRange()

    def _on_filter_len_changed(self, val):
        if val % 2 == 0:
            self.spin_filter_len.blockSignals(True)
            self.spin_filter_len.setValue(val + 1)
            self.spin_filter_len.blockSignals(False)
        self.update_plot()

    def update_plot(self):
        if self.current_data_db is None:
            return

        ftype = self.combo_filter.currentText()
        flen = self.spin_filter_len.value()

        if ftype == "None" or flen < 3:
            filtered = self.current_data_db
        elif ftype == "Moving Average":
            filtered = SpectrumFilters.apply_moving_average(self.current_data_db, flen)
        elif ftype == "Gaussian":
            filtered = SpectrumFilters.apply_gaussian(self.current_data_db, flen)

        self.curve.setData(self.current_x_axis, filtered)

    def sync_settings(self, filter_type: str, filter_len: int):
        self.combo_filter.blockSignals(True)
        self.spin_filter_len.blockSignals(True)
        try:
            if self.combo_filter.findText(filter_type) >= 0:
                self.combo_filter.setCurrentText(filter_type)
            self.spin_filter_len.setValue(max(3, int(filter_len)))
        finally:
            self.combo_filter.blockSignals(False)
            self.spin_filter_len.blockSignals(False)
        self.update_plot()

    def accept_settings(self):
        self.applied_filter_type = self.combo_filter.currentText()
        self.applied_filter_len = self.spin_filter_len.value()
        self.accept()


class TemporalOverviewTab(QWidget):
    def __init__(self):
        super().__init__()

        self._is_dark = True
        self.filter_type = "None"
        self.filter_len = 5

        self._scan_headers: List[DatHeader] = []
        self._overview_cache: Optional[np.ndarray] = None
        self.spectrogram_data = None
        self._meta_start_mhz = 0.0
        self._meta_stop_mhz = 0.0
        self._expected_bins = 0
        self._data_min = -100.0
        self._data_max = 0.0
        self._is_showing_overview = True
        self._last_slice_key = None
        self._suppress_range_update = False

        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.timeout.connect(self._refresh_viewport_slice)

        self.tuning_dialog = FilterTuningDialog(self)

        self._init_ui()

    def _init_ui(self):
        main_layout = QHBoxLayout(self)

        viz_container = QWidget()
        plot_layout = QHBoxLayout(viz_container)
        plot_layout.setContentsMargins(0, 0, 0, 0)

        self.view_box = SpectrogramViewBox()
        self.plot_widget = pg.PlotWidget(viewBox=self.view_box, title="Temporal Spectrogram (Waterfall)")
        self.plot_widget.setBackground(DARK_PLOT_BG)
        self.plot_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.plot_widget.setLabel('bottom', 'Frequency', units='MHz')
        self.plot_widget.setLabel('left', 'Time / Subscan Index')
        self.plot_widget.getPlotItem().hideButtons()

        self.image_item = pg.ImageItem(axisOrder='row-major')
        self.plot_widget.addItem(self.image_item)

        self.hist_widget = pg.HistogramLUTWidget()
        self.hist_widget.setBackground(DARK_PLOT_BG)
        self.hist_widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.hist_widget.setImageItem(self.image_item)
        # Keep histogram and levels anchored to full scan min/max rather than resetting per zoom slice
        try:
            self.image_item.sigImageChanged.disconnect(self.hist_widget.item.imageChanged)
        except (TypeError, RuntimeError):
            pass
        self.hist_widget.item.vb.setMouseEnabled(x=False, y=False)

        colormap = pg.colormap.get('viridis')
        self.hist_widget.gradient.setColorMap(colormap)

        # Top-right floating Box Zoom / Pan toggle and Reset Zoom controls
        overlay_layout = QVBoxLayout(self.plot_widget)
        overlay_layout.setContentsMargins(0, 10, 10, 0)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self.btn_pan_toggle = QPushButton("Mode: Box Zoom")
        self.btn_pan_toggle.setCheckable(True)
        self.btn_pan_toggle.setToolTip("Toggle between drawing zoom squares and dragging to pan (middle-drag always pans)")
        self.btn_pan_toggle.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_pan_toggle.toggled.connect(self._on_pan_toggled)

        self.btn_reset_zoom = QPushButton("Reset Zoom")
        self.btn_reset_zoom.setToolTip("Restore full frequency and subscan overview")
        self.btn_reset_zoom.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.btn_reset_zoom.clicked.connect(self.reset_zoom)

        btn_row.addWidget(self.btn_pan_toggle)
        btn_row.addWidget(self.btn_reset_zoom)
        overlay_layout.addLayout(btn_row)
        overlay_layout.addStretch(1)

        self._style_overlay_buttons(self._is_dark)
        self.view_box.sigRangeChanged.connect(self._on_view_range_changed)

        plot_layout.addWidget(self.plot_widget, stretch=5)
        plot_layout.addWidget(self.hist_widget, stretch=0)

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

        dsp_group = QGroupBox("1. DSP Pre-Processing")
        dsp_layout = QVBoxLayout()

        self.lbl_current_dsp = QLabel(f"Current Filter: {self.filter_type}")
        self.lbl_current_dsp.setStyleSheet("font-weight: bold; color: #4CAF50;")

        self.btn_tune = QPushButton("Open Tuning Window")
        self.btn_tune.clicked.connect(self.open_tuning_dialog)

        dsp_layout.addWidget(self.lbl_current_dsp)
        dsp_layout.addWidget(self.btn_tune)
        dsp_group.setLayout(dsp_layout)
        cmd_layout.addWidget(dsp_group)

        data_group = QGroupBox("2. Bulk Ingest")
        data_layout = QVBoxLayout()

        self.btn_load_dir = QPushButton("Load Subscan Directory")
        self.btn_load_dir.clicked.connect(self.process_directory)

        self.lbl_data_status = QLabel("Ready.")
        self.lbl_data_status.setWordWrap(True)

        data_layout.addWidget(self.btn_load_dir)
        data_layout.addWidget(self.lbl_data_status)
        data_group.setLayout(data_layout)
        cmd_layout.addWidget(data_group)

        scroll_area.setWidget(scroll_content)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.addWidget(viz_container)
        self.main_splitter.addWidget(scroll_area)
        self.main_splitter.setStretchFactor(0, VIZ_PANEL_STRETCH)
        self.main_splitter.setStretchFactor(1, SIDEBAR_PANEL_STRETCH)
        main_layout.addWidget(self.main_splitter)

    def _style_overlay_buttons(self, is_dark: bool):
        if is_dark:
            style = """
                QPushButton {
                    background-color: #3c3c3c;
                    color: white;
                    font-weight: bold;
                    font-size: 9.5pt;
                    border: 1px solid #555555;
                    border-radius: 4px;
                    padding: 3px 10px;
                }
                QPushButton:hover { background-color: #5a5a5a; }
                QPushButton:checked {
                    background-color: #2a82da;
                    border: 1px solid #4aa3ff;
                    color: white;
                }
                QPushButton:checked:hover { background-color: #3690ea; }
            """
        else:
            style = """
                QPushButton {
                    background-color: #e8e8e8;
                    color: #111111;
                    font-weight: bold;
                    font-size: 9.5pt;
                    border: 1px solid #aaaaaa;
                    border-radius: 4px;
                    padding: 3px 10px;
                }
                QPushButton:hover { background-color: #d0d0d0; }
                QPushButton:checked {
                    background-color: #2a82da;
                    border: 1px solid #1c66b0;
                    color: white;
                }
                QPushButton:checked:hover { background-color: #3690ea; }
            """
        self.btn_pan_toggle.setStyleSheet(style)
        self.btn_reset_zoom.setStyleSheet(style)

    def _on_pan_toggled(self, checked: bool):
        if checked:
            self.view_box.setMouseMode(pg.ViewBox.PanMode)
            self.btn_pan_toggle.setText("Mode: Pan")
        else:
            self.view_box.setMouseMode(pg.ViewBox.RectMode)
            self.btn_pan_toggle.setText("Mode: Box Zoom")

    def _update_filter_label(self):
        if self.filter_type == "None":
            self.lbl_current_dsp.setText("Current Filter: None")
        else:
            self.lbl_current_dsp.setText(f"Current Filter: {self.filter_type} (Len: {self.filter_len})")

    def _apply_smoothing_1d(self, arr: np.ndarray) -> np.ndarray:
        if self.filter_type == "None" or self.filter_len < 3:
            return arr
        if self.filter_type == "Moving Average":
            return SpectrumFilters.apply_moving_average(arr, self.filter_len)
        if self.filter_type == "Gaussian":
            return SpectrumFilters.apply_gaussian(arr, self.filter_len)
        return arr

    def open_tuning_dialog(self):
        self.tuning_dialog.sync_settings(self.filter_type, self.filter_len)
        if self.tuning_dialog.exec() == QDialog.DialogCode.Accepted:
            old_type, old_len = self.filter_type, self.filter_len
            self.filter_type = self.tuning_dialog.applied_filter_type
            self.filter_len = self.tuning_dialog.applied_filter_len
            self._update_filter_label()

            if (self.filter_type, self.filter_len) != (old_type, old_len) and self._scan_headers:
                was_overview = self._is_showing_overview
                res = self._build_overview_from_headers(self._scan_headers)
                if res is None:
                    self.filter_type, self.filter_len = old_type, old_len
                    self._update_filter_label()
                    return

                overview, dmin, dmax = res
                self._overview_cache = overview
                self.spectrogram_data = overview
                self._data_min = dmin
                self._data_max = dmax
                self._lock_colorbar(dmin, dmax)

                if was_overview:
                    self._show_overview_image()
                else:
                    self._last_slice_key = None
                    self._refresh_viewport_slice()

    @staticmethod
    def _discover_subscan_series(dir_path: str):
        """Group subscan *_N.dat files by base prefix while ignoring parent/standalone main files."""
        all_files = os.listdir(dir_path)
        all_files_set = set(all_files)
        series_groups = {}
        for f in all_files:
            if not f.endswith('.dat'):
                continue
            stem = f[:-4]
            # Parent cumulative scan files always have a child _0.dat file in the directory
            if f"{stem}_0.dat" in all_files_set:
                continue
            parts = stem.rsplit('_', 1)
            if len(parts) == 2 and parts[1].isdigit():
                prefix = parts[0]
                idx = int(parts[1])
                series_groups.setdefault(prefix, []).append((idx, os.path.join(dir_path, f)))

        # Real subscan series always start at index 0, filtering out standalone YYYYMMDD_HHMMSS.dat files
        return {
            prefix: items
            for prefix, items in series_groups.items()
            if any(idx == 0 for idx, _ in items)
        }

    def _build_overview_from_headers(
        self, headers: List[DatHeader]
    ) -> Optional[Tuple[np.ndarray, float, float]]:
        self._zoom_timer.stop()
        num_scans = len(headers)
        expected_bins = headers[0].num_bins
        out_cols = _pooled_cols(expected_bins, MAX_FREQ_COLS)

        progress = QProgressDialog("Generating Spectrogram...", "Cancel", 0, num_scans, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        overview = np.empty((num_scans, out_cols), dtype=np.float32)
        global_min = float('inf')
        global_max = float('-inf')

        for i, hdr in enumerate(headers):
            if progress.wasCanceled():
                progress.close()
                return None
            progress.setValue(i)

            raw_db = DatFileParser.read_bin_slice(hdr, 0, expected_bins)
            if len(raw_db) == 0:
                overview[i] = -100.0
                continue

            filt_db = self._apply_smoothing_1d(raw_db)
            row_min = float(np.nanmin(filt_db))
            row_max = float(np.nanmax(filt_db))
            if np.isfinite(row_min) and row_min < global_min:
                global_min = row_min
            if np.isfinite(row_max) and row_max > global_max:
                global_max = row_max

            overview[i] = _max_pool_1d(filt_db, MAX_FREQ_COLS)

        progress.setValue(num_scans)

        if not np.isfinite(global_min) or not np.isfinite(global_max):
            global_min, global_max = -100.0, 0.0
        elif global_max <= global_min:
            global_max = global_min + 1.0

        return overview, global_min, global_max

    def _lock_colorbar(self, dmin: float, dmax: float):
        if self._overview_cache is None:
            return
        self.image_item.setImage(self._overview_cache, autoLevels=False, levels=(dmin, dmax))
        hx, hy = self.image_item.getHistogram()
        if hx is not None and hy is not None:
            self.hist_widget.item.plot.setData(hx, hy)

        # Clear bounds before updating to prevent old limits from clamping new scan range
        self.hist_widget.item.region.setBounds([None, None])
        self.hist_widget.item.region.setBounds([dmin, dmax])
        self.hist_widget.setLevels(dmin, dmax)
        self.hist_widget.item.setHistogramRange(dmin, dmax, padding=0.02)
        self.hist_widget.item.vb.setMouseEnabled(x=False, y=False)

    def _show_overview_image(self):
        if self._overview_cache is None or not self._scan_headers:
            return
        span_mhz = self._meta_stop_mhz - self._meta_start_mhz
        num_scans = len(self._scan_headers)
        self.image_item.setImage(self._overview_cache, autoLevels=False)
        self.image_item.setRect(QRectF(self._meta_start_mhz, 0.0, span_mhz, float(num_scans)))
        self._is_showing_overview = True
        self._last_slice_key = None

    def reset_zoom(self):
        self._zoom_timer.stop()
        if not self._scan_headers or self._overview_cache is None:
            return
        self._suppress_range_update = True
        try:
            self._show_overview_image()
            self.view_box.setRange(
                xRange=(self._meta_start_mhz, self._meta_stop_mhz),
                yRange=(0.0, float(len(self._scan_headers))),
                padding=0.0,
            )
        finally:
            self._suppress_range_update = False

    def _on_view_range_changed(self):
        if self._suppress_range_update or not self._scan_headers or self._overview_cache is None:
            return
        self._zoom_timer.start(ZOOM_DEBOUNCE_MS)

    def _refresh_viewport_slice(self):
        if not self._scan_headers or self._overview_cache is None:
            return

        if self._expected_bins <= MAX_FREQ_COLS:
            if not self._is_showing_overview:
                self._show_overview_image()
            return

        x_range, y_range = self.view_box.viewRange()
        num_scans = len(self._scan_headers)
        span_mhz = self._meta_stop_mhz - self._meta_start_mhz
        bin_step_mhz = span_mhz / self._expected_bins

        x_min = max(self._meta_start_mhz, min(float(x_range[0]), self._meta_stop_mhz))
        x_max = max(x_min, min(float(x_range[1]), self._meta_stop_mhz))
        y_min = max(0.0, min(float(y_range[0]), float(num_scans)))
        y_max = max(y_min, min(float(y_range[1]), float(num_scans)))

        if (
            x_min <= self._meta_start_mhz + bin_step_mhz
            and x_max >= self._meta_stop_mhz - bin_step_mhz
            and y_min <= 0.01
            and y_max >= num_scans - 0.01
        ):
            if not self._is_showing_overview:
                self._show_overview_image()
            return

        vis_b0 = int(np.floor((x_min - self._meta_start_mhz) / bin_step_mhz))
        vis_b1 = int(np.ceil((x_max - self._meta_start_mhz) / bin_step_mhz))
        margin = max(16, int((vis_b1 - vis_b0) * 0.05))
        b0 = max(0, min(vis_b0 - margin, self._expected_bins - 1))
        b1 = max(b0 + 1, min(vis_b1 + margin, self._expected_bins))

        s0 = max(0, min(int(np.floor(y_min)), num_scans - 1))
        s1 = max(s0 + 1, min(int(np.ceil(y_max)), num_scans))

        slice_key = (b0, b1, s0, s1)
        if slice_key == self._last_slice_key and not self._is_showing_overview:
            return

        pad = (self.filter_len // 2) if (self.filter_type != "None" and self.filter_len >= 3) else 0
        read_b0 = max(0, b0 - pad)
        read_b1 = min(self._expected_bins, b1 + pad)
        trim_left = b0 - read_b0
        slice_bins = b1 - b0

        out_cols = _pooled_cols(slice_bins, MAX_FREQ_COLS)
        slice_img = np.empty((s1 - s0, out_cols), dtype=np.float32)

        for out_r, scan_idx in enumerate(range(s0, s1)):
            raw = DatFileParser.read_bin_slice(self._scan_headers[scan_idx], read_b0, read_b1)
            if len(raw) == 0:
                slice_img[out_r] = self._data_min
                continue
            filt = self._apply_smoothing_1d(raw)
            cropped = filt[trim_left : trim_left + slice_bins]
            if len(cropped) < slice_bins:
                cropped = np.pad(cropped, (0, slice_bins - len(cropped)), mode='edge')
            slice_img[out_r] = _max_pool_1d(cropped, MAX_FREQ_COLS)

        self.image_item.setImage(slice_img, autoLevels=False)
        self.image_item.setRect(
            QRectF(
                self._meta_start_mhz + b0 * bin_step_mhz,
                float(s0),
                slice_bins * bin_step_mhz,
                float(s1 - s0),
            )
        )
        self._is_showing_overview = False
        self._last_slice_key = slice_key

    def process_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Select Subscan Directory")
        if not dir_path:
            return

        series_groups = self._discover_subscan_series(dir_path)

        if not series_groups:
            QMessageBox.warning(self, "No Subscans", "Could not find any subscan series (ex. *_0.dat, *_1.dat) in this directory.")
            return

        if len(series_groups) > 1:
            sorted_prefixes = sorted(series_groups.keys())
            choices = [f"{p} ({len(series_groups[p])} files)" for p in sorted_prefixes]
            choice, ok = QInputDialog.getItem(
                self,
                "Select Scan Series",
                "Multiple subscan series found in directory.\nSelect which scan series to load:",
                choices,
                0,
                False,
            )
            if not ok:
                return
            selected_prefix = sorted_prefixes[choices.index(choice)]
            subscans = series_groups[selected_prefix]
        else:
            subscans = next(iter(series_groups.values()))

        # Sort mathematically by index
        subscans.sort(key=lambda x: x[0])
        filepaths = [s[1] for s in subscans]

        valid_headers: List[DatHeader] = []
        meta_start_mhz = 0.0
        meta_stop_mhz = 0.0
        expected_bins = 0
        skipped_mismatch = 0

        for fpath in filepaths:
            hdr = DatFileParser.parse_header(fpath)
            if not hdr or hdr.num_bins <= 0 or hdr.stop_freq_mhz <= hdr.start_freq_mhz:
                continue

            if not valid_headers:
                meta_start_mhz = hdr.start_freq_mhz
                meta_stop_mhz = hdr.stop_freq_mhz
                expected_bins = hdr.num_bins
            elif (
                hdr.num_bins != expected_bins
                or hdr.start_freq_mhz != meta_start_mhz
                or hdr.stop_freq_mhz != meta_stop_mhz
            ):
                skipped_mismatch += 1
                continue

            valid_headers.append(hdr)

        if not valid_headers:
            self.lbl_data_status.setText("Error: No valid data parsed.")
            return

        res = self._build_overview_from_headers(valid_headers)
        if res is None:
            return

        overview, dmin, dmax = res
        num_scans = len(valid_headers)
        span_mhz = meta_stop_mhz - meta_start_mhz
        bin_step_mhz = span_mhz / expected_bins

        self._zoom_timer.stop()
        self._scan_headers = valid_headers
        self._overview_cache = overview
        self.spectrogram_data = overview
        self._meta_start_mhz = meta_start_mhz
        self._meta_stop_mhz = meta_stop_mhz
        self._expected_bins = expected_bins
        self._data_min = dmin
        self._data_max = dmax

        self._suppress_range_update = True
        try:
            self.view_box.setLimits(
                xMin=None, xMax=None, yMin=None, yMax=None, minXRange=None, minYRange=None
            )
            self.view_box.setLimits(
                xMin=meta_start_mhz,
                xMax=meta_stop_mhz,
                yMin=0.0,
                yMax=float(num_scans),
                minXRange=max(bin_step_mhz * 4.0, 1e-6),
                minYRange=min(1.0, float(num_scans)),
            )
            self._lock_colorbar(dmin, dmax)
            self.image_item.setRect(QRectF(meta_start_mhz, 0.0, span_mhz, float(num_scans)))
            self.view_box.setRange(
                xRange=(meta_start_mhz, meta_stop_mhz),
                yRange=(0.0, float(num_scans)),
                padding=0.0,
            )
            self._is_showing_overview = True
            self._last_slice_key = None
        finally:
            self._suppress_range_update = False

        status_text = (
            f"Spectrogram built successfully.\n\n"
            f"Files: {num_scans}\n"
            f"Span: {meta_start_mhz:g} - {meta_stop_mhz:g} MHz\n"
            f"Bins/file: {expected_bins:,}"
        )
        if skipped_mismatch > 0:
            status_text += f"\nSkipped (size mismatch): {skipped_mismatch}"
        self.lbl_data_status.setText(status_text)

    def update_theme(self, is_dark: bool):
        self._is_dark = is_dark
        bg = DARK_PLOT_BG if is_dark else LIGHT_PLOT_BG
        fg = 'w' if is_dark else 'k'
        grid_color = DARK_GRID_COLOR if is_dark else LIGHT_GRID_COLOR

        self.plot_widget.setBackground(bg)
        self.hist_widget.setBackground(bg)
        self.hist_widget.item.axis.setPen(fg)
        self.hist_widget.item.axis.setTextPen(fg)
        self.tuning_dialog.plot_widget.setBackground(bg)

        for plot in [self.plot_widget, self.tuning_dialog.plot_widget]:
            plot.getAxis('bottom').setPen(fg)
            plot.getAxis('left').setPen(fg)
            plot.getAxis('bottom').setTextPen(fg)
            plot.getAxis('left').setTextPen(fg)

        self._style_overlay_buttons(is_dark)
        apply_opaque_grid(self.tuning_dialog.plot_widget, grid_color)
