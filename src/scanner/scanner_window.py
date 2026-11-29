import os
import datetime
import logging
from PyQt6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                             QFormLayout, QComboBox, QSpinBox,
                             QLineEdit, QPushButton, QCheckBox, QLabel, QFileDialog,
                             QGroupBox, QMessageBox, QPlainTextEdit, QSizePolicy)
from PyQt6.QtCore import Qt, pyqtSignal, QObject

from scanner.file_io import AtomicSaver
from scanner.orchestrator import ScanOrchestrator
from scanner.radio.hackrf import HackRFBackend


class LogEmitter(QObject):
    new_log = pyqtSignal(str)


class GUILogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.emitter = LogEmitter()
        self.setFormatter(logging.Formatter('[%(asctime)s] %(message)s', '%H:%M:%S'))

    def emit(self, record):
        msg = self.format(record)
        self.emitter.new_log.emit(msg)


class ScannerWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SDR Survey Tool")
        self.setMinimumSize(600, 400)

        self.radio_backend = None
        self.orchestrator = None
        self._auto_filename = True
        self._had_error = False

        self._init_ui()
        self._setup_orchestrator()
        self._setup_gui_logger()

    def _setup_gui_logger(self):
        self.gui_logger = GUILogHandler()
        self.gui_logger.setLevel(logging.INFO)
        self.gui_logger.emitter.new_log.connect(self.console_output.appendPlainText)
        logging.getLogger().addHandler(self.gui_logger)

    def _init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)

        hw_group = QGroupBox("Radio Hardware")
        hw_layout = QFormLayout()
        self.combo_radio = QComboBox()
        self.combo_radio.addItems(["HackRF"])
        hw_layout.addRow("Select SDR:", self.combo_radio)
        hw_group.setLayout(hw_layout)
        main_layout.addWidget(hw_group)

        radio_group = QGroupBox("Radio Settings (HackRF Defaults)")
        radio_layout = QFormLayout()

        self.chk_rf_amp = QCheckBox("Enable (+14 dB)")
        self.spin_if_gain = QSpinBox()
        self.spin_if_gain.setRange(0, 40)
        self.spin_if_gain.setSingleStep(8)
        self.spin_if_gain.setValue(16)
        self.spin_if_gain.setSuffix(" dB")

        self.spin_bb_gain = QSpinBox()
        self.spin_bb_gain.setRange(0, 62)
        self.spin_bb_gain.setSingleStep(2)
        self.spin_bb_gain.setValue(18)
        self.spin_bb_gain.setSuffix(" dB")

        self.cmb_bin_width = QComboBox()
        self.cmb_bin_width.addItems(["2445", "5000", "10000", "20000", "50000", "100000", "250000", "500000"])
        self.cmb_bin_width.setCurrentText("5000")

        radio_layout.addRow("RF Amp:", self.chk_rf_amp)
        radio_layout.addRow("IF Gain (LNA):", self.spin_if_gain)
        radio_layout.addRow("BB Gain (VGA):", self.spin_bb_gain)
        radio_layout.addRow("FFT Bin Width (Hz):", self.cmb_bin_width)
        radio_group.setLayout(radio_layout)
        main_layout.addWidget(radio_group)

        scan_group = QGroupBox("Scan Parameters")
        scan_layout = QFormLayout()

        self.spin_start_freq = QSpinBox()
        self.spin_start_freq.setRange(1, 6000)
        self.spin_start_freq.setValue(100)
        self.spin_start_freq.setSuffix(" MHz")
        self.spin_start_freq.valueChanged.connect(self._on_freq_changed)

        self.spin_stop_freq = QSpinBox()
        self.spin_stop_freq.setRange(1, 6000)
        self.spin_stop_freq.setValue(500)
        self.spin_stop_freq.setSuffix(" MHz")
        self.spin_stop_freq.valueChanged.connect(self._on_freq_changed)

        dur_layout = QHBoxLayout()
        self.spin_dur_hours = QSpinBox(); self.spin_dur_hours.setRange(0, 999); self.spin_dur_hours.setSuffix(" hrs")
        self.spin_dur_mins = QSpinBox(); self.spin_dur_mins.setRange(0, 59); self.spin_dur_mins.setSuffix(" mins")
        self.spin_dur_hours.setValue(1)
        dur_layout.addWidget(self.spin_dur_hours)
        dur_layout.addWidget(self.spin_dur_mins)

        scan_layout.addRow("Start Frequency:", self.spin_start_freq)
        scan_layout.addRow("Stop Frequency:", self.spin_stop_freq)
        scan_layout.addRow("Scan Duration:", dur_layout)
        scan_group.setLayout(scan_layout)
        main_layout.addWidget(scan_group)

        file_group = QGroupBox("Output Settings")
        file_layout = QFormLayout()

        dir_layout = QHBoxLayout()
        self.le_save_dir = QLineEdit(os.getcwd())
        self.btn_browse = QPushButton("Browse")
        self.btn_browse.clicked.connect(self.browse_directory)
        dir_layout.addWidget(self.le_save_dir)
        dir_layout.addWidget(self.btn_browse)

        name_layout = QHBoxLayout()
        self.le_filename = QLineEdit()
        self.le_filename.textEdited.connect(self._on_filename_edited)
        self.btn_autogen = QPushButton("Auto Gen")
        self.btn_autogen.clicked.connect(self._on_autogen_clicked)
        name_layout.addWidget(self.le_filename)
        name_layout.addWidget(self.btn_autogen)

        subscan_layout = QHBoxLayout()
        self.chk_subscan = QCheckBox("Enable Subscans")
        self.spin_subscan_interval = QSpinBox()
        self.spin_subscan_interval.setRange(1, 999); self.spin_subscan_interval.setValue(30); self.spin_subscan_interval.setSuffix(" mins")
        self.spin_subscan_interval.setEnabled(False)
        self.chk_subscan.toggled.connect(self.spin_subscan_interval.setEnabled)
        subscan_layout.addWidget(self.chk_subscan)
        subscan_layout.addWidget(self.spin_subscan_interval)

        file_layout.addRow("Save Directory:", dir_layout)
        file_layout.addRow("Base Filename:", name_layout)
        file_layout.addRow("Subscans:", subscan_layout)
        file_group.setLayout(file_layout)
        main_layout.addWidget(file_group)

        control_layout = QHBoxLayout()
        self.btn_start = QPushButton("START SCAN")
        self.btn_start.setStyleSheet("font-weight: bold; background-color: #4CAF50; color: white; padding: 10px;")
        self.btn_start.clicked.connect(self.start_scan)

        self.btn_stop = QPushButton("STOP EARLY")
        self.btn_stop.setStyleSheet("font-weight: bold; background-color: #f44336; color: white; padding: 10px;")
        self.btn_stop.clicked.connect(self.early_stop)
        self.btn_stop.setEnabled(False)

        control_layout.addWidget(self.btn_start)
        control_layout.addWidget(self.btn_stop)
        main_layout.addLayout(control_layout)

        self.lbl_status = QLabel("Ready.")
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_status.setStyleSheet("font-weight: bold; color: #555;")
        main_layout.addWidget(self.lbl_status)

        self.console_output = QPlainTextEdit()
        self.console_output.setReadOnly(True)
        self.console_output.setStyleSheet("background-color: #1e1e1e; color: #00ff00; font-family: monospace;")
        self.console_output.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        main_layout.addWidget(self.console_output, stretch=1)

        self.generate_filename()

    def _setup_orchestrator(self):
        self.radio_backend = HackRFBackend()
        self.orchestrator = ScanOrchestrator(self.radio_backend)

        self.orchestrator.status_msg.connect(self.update_status)
        self.orchestrator.scan_started.connect(self.on_scan_started)
        self.orchestrator.scan_stopped.connect(self.on_scan_stopped)
        self.orchestrator.error_occurred.connect(self.on_error)
        self.orchestrator.hardware_reset_required.connect(self.prompt_hardware_reset)

    def browse_directory(self):
        dir_path = QFileDialog.getExistingDirectory(self, "Select Save Directory")
        if dir_path:
            self.le_save_dir.setText(dir_path)

    def _on_freq_changed(self):
        if self._auto_filename:
            self.generate_filename()

    def _on_filename_edited(self):
        self._auto_filename = False

    def _on_autogen_clicked(self):
        self._auto_filename = True
        self.generate_filename()

    def generate_filename(self):
        start = self.spin_start_freq.value()
        stop = self.spin_stop_freq.value()
        timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.le_filename.setText(f"scan_{start}M_{stop}M_{timestamp}.dat")

    def start_scan(self):
        if self.orchestrator and self.orchestrator.isRunning():
            return

        start_freq = self.spin_start_freq.value()
        stop_freq = self.spin_stop_freq.value()
        if start_freq >= stop_freq:
            QMessageBox.warning(self, "Invalid Input", "Start Frequency must be less than Stop Frequency.")
            return

        total_minutes = (self.spin_dur_hours.value() * 60) + self.spin_dur_mins.value()
        if total_minutes <= 0:
            QMessageBox.warning(self, "Invalid Input", "Scan duration must be > 0.")
            return

        save_dir = self.le_save_dir.text().strip()
        if not save_dir:
            QMessageBox.warning(self, "Invalid Input", "Save Directory cannot be empty.")
            return

        if self._auto_filename:
            self.generate_filename()

        base_filename = self.le_filename.text().strip()
        if not AtomicSaver.normalize_base(base_filename):
            QMessageBox.warning(self, "Invalid Input", "Base Filename cannot be empty.")
            return

        subscan_enabled = self.chk_subscan.isChecked()
        subscan_interval = self.spin_subscan_interval.value()
        if subscan_enabled:
            if subscan_interval > total_minutes:
                QMessageBox.warning(
                    self,
                    "Invalid Input",
                    "Subscan interval cannot exceed total scan duration (no complete subscans would be saved).",
                )
                return

            remainder_mins = total_minutes % subscan_interval
            if remainder_mins != 0:
                full_subscans = total_minutes // subscan_interval
                reply = QMessageBox.question(
                    self,
                    "Subscan Remainder Notice",
                    f"Scan duration ({total_minutes} mins) is not evenly divisible by the subscan interval "
                    f"({subscan_interval} mins).\n\n"
                    f"Only {full_subscans} complete subscan(s) will be saved; the final {remainder_mins} min(s) "
                    f"will be recorded in the main cumulative file only.\n\nProceed?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

        existing = AtomicSaver.find_existing_outputs(save_dir, base_filename)
        if existing:
            reply = QMessageBox.question(
                self,
                "Overwrite Existing Scan Files?",
                f"Found {len(existing)} existing file(s) matching '{AtomicSaver.normalize_base(base_filename)}' "
                f"in:\n{save_dir}\n\n"
                f"Starting this scan will overwrite the main file and clear stale subscan files. Proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            AtomicSaver.clear_existing_subscans(save_dir, base_filename)

        config = {
            'start_freq': start_freq,
            'stop_freq': stop_freq,
            'bin_width': int(self.cmb_bin_width.currentText()),
            'rf_amp': 1 if self.chk_rf_amp.isChecked() else 0,
            'if_gain': self.spin_if_gain.value(),
            'bb_gain': self.spin_bb_gain.value(),
            'save_dir': save_dir,
            'base_filename': base_filename,
            'subscan_enabled': subscan_enabled,
            'subscan_interval_min': subscan_interval,
            'scan_duration_sec': total_minutes * 60,
        }

        self._had_error = False
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._toggle_inputs(False)

        self.orchestrator.configure(config)
        self.orchestrator.start()

    def early_stop(self):
        self.stop_scan(early=True)

    def stop_scan(self, early=True):
        if self.orchestrator and self.orchestrator.isRunning():
            self.orchestrator.stop(early_termination=early)
            self.btn_stop.setEnabled(False)

    def update_status(self, msg: str):
        self.lbl_status.setText(msg)

    def on_scan_started(self):
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._toggle_inputs(False)

    def on_scan_stopped(self):
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._toggle_inputs(True)
        self.update_status("Scan Failed / Aborted." if self._had_error else "Scan Complete / Stopped.")

    def on_error(self, err_msg: str):
        self._had_error = True
        QMessageBox.critical(self, "Scan Error", err_msg)
        self.stop_scan(early=True)

    def prompt_hardware_reset(self):
        QMessageBox.critical(self, "Hardware Locked", "Fatal error: SDR hardware reset required.")

    def _toggle_inputs(self, state: bool):
        self.combo_radio.setEnabled(state)
        self.chk_rf_amp.setEnabled(state)
        self.spin_if_gain.setEnabled(state)
        self.spin_bb_gain.setEnabled(state)
        self.cmb_bin_width.setEnabled(state)
        self.spin_start_freq.setEnabled(state)
        self.spin_stop_freq.setEnabled(state)
        self.spin_dur_hours.setEnabled(state)
        self.spin_dur_mins.setEnabled(state)
        self.le_save_dir.setEnabled(state)
        self.btn_browse.setEnabled(state)
        self.le_filename.setEnabled(state)
        self.btn_autogen.setEnabled(state)
        self.chk_subscan.setEnabled(state)
        self.spin_subscan_interval.setEnabled(state and self.chk_subscan.isChecked())

    def closeEvent(self, event):
        if self.orchestrator and self.orchestrator.isRunning():
            reply = QMessageBox.question(
                self,
                'Exit',
                "Stop scan and exit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.early_stop()
                self.orchestrator.wait(3000)
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()
