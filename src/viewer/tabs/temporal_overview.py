import os
import numpy as np
import pyqtgraph as pg
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                             QLabel, QFileDialog, QGroupBox,
                             QMessageBox, QComboBox, QSpinBox,
                             QDialog, QScrollArea, QFrame, QProgressDialog,
                             QSizePolicy, QSplitter, QInputDialog)
from PyQt6.QtCore import Qt, QRectF

from viewer.data_parser import DatFileParser
from viewer.dsp_utils import SpectrumFilters
from viewer.plot_utils import (DARK_PLOT_BG, DARK_GRID_COLOR, LIGHT_PLOT_BG,
                               LIGHT_GRID_COLOR, apply_opaque_grid)

VIZ_PANEL_STRETCH = 1
SIDEBAR_PANEL_STRETCH = 0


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

    def accept_settings(self):
        self.applied_filter_type = self.combo_filter.currentText()
        self.applied_filter_len = self.spin_filter_len.value()
        self.accept()


class TemporalOverviewTab(QWidget):
    def __init__(self):
        super().__init__()

        self.filter_type = "None"
        self.filter_len = 5
        self.spectrogram_data = None

        self.tuning_dialog = FilterTuningDialog(self)

        self._init_ui()

    def _init_ui(self):
        main_layout = QHBoxLayout(self)

        viz_container = QWidget()
        plot_layout = QHBoxLayout(viz_container)
        plot_layout.setContentsMargins(0, 0, 0, 0)

        self.plot_widget = pg.PlotWidget(title="Temporal Spectrogram (Waterfall)")
        self.plot_widget.setBackground(DARK_PLOT_BG)
        self.plot_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.plot_widget.setLabel('bottom', 'Frequency', units='MHz')
        self.plot_widget.setLabel('left', 'Time / Subscan Index')

        self.image_item = pg.ImageItem()
        self.plot_widget.addItem(self.image_item)

        self.hist_widget = pg.HistogramLUTWidget()
        self.hist_widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.hist_widget.setImageItem(self.image_item)

        colormap = pg.colormap.get('viridis')
        self.hist_widget.gradient.setColorMap(colormap)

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

    def open_tuning_dialog(self):
        if self.tuning_dialog.exec() == QDialog.DialogCode.Accepted:
            self.filter_type = self.tuning_dialog.applied_filter_type
            self.filter_len = self.tuning_dialog.applied_filter_len

            if self.filter_type == "None":
                self.lbl_current_dsp.setText("Current Filter: None")
            else:
                self.lbl_current_dsp.setText(f"Current Filter: {self.filter_type} (Len: {self.filter_len})")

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

        progress = QProgressDialog("Generating Spectrogram.", "Cancel", 0, len(filepaths), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)

        data_rows = []
        meta_start_mhz = 0
        meta_stop_mhz = 0
        expected_bins = None
        skipped_mismatch = 0

        for i, fpath in enumerate(filepaths):
            if progress.wasCanceled():
                break
            progress.setValue(i)

            data = DatFileParser.parse(fpath)
            if not data or len(data.data_db) == 0:
                continue

            if not data_rows:
                meta_start_mhz = data.start_freq_mhz
                meta_stop_mhz = data.stop_freq_mhz
                expected_bins = len(data.data_db)
            elif len(data.data_db) != expected_bins:
                skipped_mismatch += 1
                continue

            raw_db = data.data_db

            # Apply chosen filter
            if self.filter_type == "None" or self.filter_len < 3:
                filt_db = raw_db
            elif self.filter_type == "Moving Average":
                filt_db = SpectrumFilters.apply_moving_average(raw_db, self.filter_len)
            elif self.filter_type == "Gaussian":
                filt_db = SpectrumFilters.apply_gaussian(raw_db, self.filter_len)

            data_rows.append(filt_db)

        progress.setValue(len(filepaths))

        if not data_rows:
            self.lbl_data_status.setText("Error: No valid data parsed.")
            return

        self.spectrogram_data = np.vstack(data_rows)
        num_scans, num_bins = self.spectrogram_data.shape

        # pyqtgraph ImageItem expects data in (x, y) orientation.
        # vstack makes it (Time, Freq). We transpose to (Freq, Time)
        self.image_item.setImage(self.spectrogram_data.T)

        # Geographically map the pixels to real MHz
        span_mhz = meta_stop_mhz - meta_start_mhz
        rect = QRectF(meta_start_mhz, 0, span_mhz, num_scans)
        self.image_item.setRect(rect)

        # Auto-level the colorbar based on actual data bounds
        self.hist_widget.setLevels(np.min(self.spectrogram_data), np.max(self.spectrogram_data))
        self.plot_widget.autoRange()

        status_text = f"Spectrogram built successfully.\n\nFiles: {num_scans}\nSpan: {meta_start_mhz} - {meta_stop_mhz} MHz"
        if skipped_mismatch > 0:
            status_text += f"\nSkipped (size mismatch): {skipped_mismatch}"
        self.lbl_data_status.setText(status_text)

    def update_theme(self, is_dark: bool):
        bg = DARK_PLOT_BG if is_dark else LIGHT_PLOT_BG
        fg = 'w' if is_dark else 'k'
        grid_color = DARK_GRID_COLOR if is_dark else LIGHT_GRID_COLOR

        self.plot_widget.setBackground(bg)
        self.tuning_dialog.plot_widget.setBackground(bg)

        for plot in [self.plot_widget, self.tuning_dialog.plot_widget]:
            plot.getAxis('bottom').setPen(fg)
            plot.getAxis('left').setPen(fg)
            plot.getAxis('bottom').setTextPen(fg)
            plot.getAxis('left').setTextPen(fg)

        apply_opaque_grid(self.tuning_dialog.plot_widget, grid_color)
