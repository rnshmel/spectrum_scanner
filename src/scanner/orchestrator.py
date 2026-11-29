from PyQt6.QtCore import QThread, pyqtSignal, QMutex, QMutexLocker
import time
import datetime
import logging
from enum import Enum

from scanner.max_hold import MaxHoldTracker
from scanner.file_io import AtomicSaver
from scanner.radio.base import RadioBackend


class State(Enum):
    IDLE = 1
    CALIBRATING = 2
    RUNNING = 3
    ERROR = 4
    STOPPING = 5


class ScanOrchestrator(QThread):
    status_msg = pyqtSignal(str)
    scan_started = pyqtSignal()
    scan_stopped = pyqtSignal()
    error_occurred = pyqtSignal(str)
    hardware_reset_required = pyqtSignal()

    def __init__(self, radio_backend: RadioBackend, parent=None):
        super().__init__(parent)
        self.radio = radio_backend
        self.state = State.IDLE
        self.logger = logging.getLogger(__name__)

        self.config = {}
        self.is_running = False
        self._mutex = QMutex()

        self.watchdog_timeout = 5.0
        self.save_interval = 10.0

        self.subscan_count = 0
        self.tracker = None
        self.saver = None
        self.current_plan = None
        self._stopped_early = False

        # Metrics for logging
        self.chunk_counter = 0
        self.last_log_time = 0.0

    def configure(self, config_dict: dict):
        with QMutexLocker(self._mutex):
            self.config = dict(config_dict)
            self.subscan_count = 0
            self._stopped_early = False
            self.state = State.IDLE

    def stop(self, early_termination=True):
        with QMutexLocker(self._mutex):
            if not self.is_running or self.state == State.STOPPING:
                return
            self.is_running = False
            self.state = State.STOPPING
            self._stopped_early = early_termination

        self.logger.info(f"Stopping scan. (Early Termination: {early_termination})")
        self.status_msg.emit("Stopping scan.")
        self.radio.stop_scan()

    def run(self):
        with QMutexLocker(self._mutex):
            self.is_running = True
            self.state = State.CALIBRATING

        self.tracker = None
        self.saver = None
        self.current_plan = None
        subscan_enabled = self.config.get('subscan_enabled', False)

        try:
            self.logger.info("Hardware Calibrating.")
            self.status_msg.emit("Hardware Calibrating.")

            # Start the Radio and receive the mapped plan
            self.current_plan = self.radio.start_scan(self.config)

            with QMutexLocker(self._mutex):
                cancelled_during_calib = (not self.is_running) or (self.state == State.STOPPING)

            if cancelled_during_calib:
                self.logger.info("Scan cancelled during calibration.")
                return

            if not self.current_plan:
                with QMutexLocker(self._mutex):
                    self.state = State.ERROR
                    self.is_running = False
                self.error_occurred.emit("Failed to initialize or calibrate radio.")
                self.status_msg.emit("Calibration failed.")
                return

            # Initialize DSP and IO based on the Plan
            self.tracker = MaxHoldTracker(self.current_plan.total_bins, subscan_enabled)
            self.saver = AtomicSaver(self.config.get('save_dir'), self.config.get('base_filename'))

            with QMutexLocker(self._mutex):
                if not self.is_running or self.state == State.STOPPING:
                    return
                self.state = State.RUNNING

            self.scan_started.emit()
            run_msg = f"Running [{self.current_plan.actual_start_mhz}M - {self.current_plan.actual_stop_mhz}M]"
            self.logger.info(run_msg)
            self.status_msg.emit(run_msg)

            start_time = time.monotonic()
            last_data_time = start_time
            last_save_time = start_time
            self.last_log_time = start_time
            self.chunk_counter = 0

            subscan_interval_sec = self.config.get('subscan_interval_min', 30) * 60.0
            scan_duration_sec = self.config.get('scan_duration_sec', 0)
            next_subscan_time = start_time + subscan_interval_sec
            expected_subscans = (
                int(scan_duration_sec // subscan_interval_sec)
                if (subscan_enabled and scan_duration_sec > 0 and subscan_interval_sec > 0)
                else 0
            )
            next_milestone_pct = 20

            # Core Acquisition Loop
            while True:
                with QMutexLocker(self._mutex):
                    running = self.is_running
                if not running:
                    break

                chunk = self.radio.read_chunk(timeout=1.0)
                current_time = time.monotonic()

                if chunk:
                    # Any chunk (data or heartbeat) resets the Watchdog
                    last_data_time = current_time

                    if chunk.start_index != -1:
                        # Valid mapped chunk, pass to DSP layer
                        self.tracker.update(chunk)
                        self.chunk_counter += 1
                else:
                    with QMutexLocker(self._mutex):
                        running = self.is_running
                    if not running:
                        break
                    if current_time - last_data_time > self.watchdog_timeout:
                        self.logger.warning("Watchdog triggered.")
                        if not self._attempt_recovery():
                            break
                        last_data_time = time.monotonic()

                elapsed = current_time - start_time

                # Single-clock scan duration enforcement
                if scan_duration_sec > 0 and elapsed >= scan_duration_sec:
                    with QMutexLocker(self._mutex):
                        if self.state != State.STOPPING:
                            self.state = State.STOPPING
                            self._stopped_early = False
                        self.is_running = False
                    self.logger.info("Configured scan duration reached.")
                    break

                # Milestone Progress Check
                if scan_duration_sec > 0:
                    if (elapsed / scan_duration_sec) * 100 >= next_milestone_pct and next_milestone_pct <= 80:
                        self.logger.info(f"Scan progress: {next_milestone_pct}% complete.")
                        next_milestone_pct += 20

                # Status Check (Every 60 seconds)
                if (current_time - self.last_log_time) >= 60.0:
                    self.logger.debug(f"Status Update: Processed {self.chunk_counter} chunks in the last 60 seconds.")
                    self.chunk_counter = 0
                    self.last_log_time = current_time

                # Save check (main array checkpoint only)
                if (current_time - last_save_time) > self.save_interval:
                    self._checkpoint_data()
                    last_save_time = current_time

                # Subscan rotation on a fixed deadline grid
                while subscan_enabled and current_time >= next_subscan_time:
                    if scan_duration_sec <= 0 or (
                        self.subscan_count < expected_subscans
                        and (start_time + scan_duration_sec - next_subscan_time) > 1e-6
                    ):
                        self._rotate_subscan()
                    next_subscan_time += subscan_interval_sec

            # Teardown
            self.radio.stop_scan()
            with QMutexLocker(self._mutex):
                end_state = self.state

            if end_state in (State.RUNNING, State.STOPPING):
                self._checkpoint_data()
            elif end_state == State.ERROR and subscan_enabled and self.saver:
                self.saver.remove_subscan(self.subscan_count)

        finally:
            self.radio.stop_scan()
            with QMutexLocker(self._mutex):
                self.is_running = False
                self.state = State.IDLE
            self.scan_stopped.emit()
            self.logger.info("Scan stopped.")
            self.status_msg.emit("Scan stopped.")

    def _checkpoint_data(self, save_subscan: bool = False):
        if not self.tracker or not self.saver or not self.current_plan:
            return

        meta = {
            'start_freq_mhz': self.current_plan.actual_start_mhz,
            'stop_freq_mhz': self.current_plan.actual_stop_mhz,
            'bin_width_hz': self.config['bin_width'],
            'timestamp': datetime.datetime.now().isoformat(),
        }

        self.saver.save_main(self.tracker.get_main_array(), meta)
        if self.config.get('subscan_enabled'):
            sub_array = self.tracker.get_subscan_array()

            with QMutexLocker(self._mutex):
                cur_state = self.state
                stopped_early = self._stopped_early

            if cur_state == State.STOPPING:
                if stopped_early:
                    self.logger.info("Scan terminated early. Discarding partial subscan.")
                    self.saver.remove_subscan(self.subscan_count)
                else:
                    scan_duration_sec = self.config.get('scan_duration_sec', 0)
                    subscan_interval_sec = self.config.get('subscan_interval_min', 30) * 60.0

                    if scan_duration_sec > 0 and subscan_interval_sec > 0:
                        expected_subscans = int(scan_duration_sec // subscan_interval_sec)

                        if self.subscan_count < expected_subscans:
                            self.logger.info(
                                f"Graceful shutdown: Writing final subscan ({self.subscan_count + 1}/{expected_subscans})."
                            )
                            self.saver.save_subscan(sub_array, self.subscan_count, meta)
                        else:
                            self.logger.info(
                                f"Graceful shutdown: Expected {expected_subscans} subscans met. Discarding remainder."
                            )
                            self.saver.remove_subscan(self.subscan_count)
                    else:
                        self.saver.remove_subscan(self.subscan_count)
            elif save_subscan:
                self.saver.save_subscan(sub_array, self.subscan_count, meta)

    def _rotate_subscan(self):
        self.logger.info(f"Subscan interval reached. Saving subscan {self.subscan_count}.")
        self._checkpoint_data(save_subscan=True)
        if self.tracker:
            self.tracker.reset_subscan()
        self.subscan_count += 1

    def _still_running(self) -> bool:
        with QMutexLocker(self._mutex):
            return self.is_running and self.state != State.STOPPING

    def _attempt_recovery(self) -> bool:
        self.radio.stop_scan()
        if not self._still_running():
            return False

        if self.radio.reset_radio():
            self.status_msg.emit("Software reset successful. Recalibrating.")
            for _ in range(10):
                if not self._still_running():
                    return False
                time.sleep(0.1)

            new_plan = self.radio.start_scan(self.config)
            if not self._still_running():
                self.radio.stop_scan()
                return False

            if new_plan:
                if self.current_plan and new_plan.total_bins != self.current_plan.total_bins:
                    self.logger.error(
                        f"Hardware layout changed after reset ({self.current_plan.total_bins} -> {new_plan.total_bins} bins). "
                        f"Aborting to protect cumulative scan data."
                    )
                    self.radio.stop_scan()
                else:
                    self.current_plan = new_plan
                    run_msg = f"Running [{self.current_plan.actual_start_mhz}M - {self.current_plan.actual_stop_mhz}M]"
                    self.status_msg.emit(run_msg)
                    return True

        with QMutexLocker(self._mutex):
            if self.state == State.STOPPING:
                return False
            self.is_running = False
            self.state = State.ERROR
        self.error_occurred.emit("Hardware reset required.")
        self.hardware_reset_required.emit()
        return False
