import subprocess
import threading
import queue
import logging
import time
import struct
from typing import Optional, Tuple

from scanner.radio.base import RadioBackend, SweepChunk, CalibrationPlan
import numpy as np

MAX_PAYLOAD_BYTES = 16_000_000

# messages I want to display
_BENIGN_STDERR_PREFIXES = (
    "call hackrf_",
    "Sweeping from ",
    "Stop with Ctrl-C",
    "Total sweeps:",
    "Caught signal ",
    "hackrf_close() done",
    "hackrf_exit() done",
    "fclose() done",
)


class HackRFBackend(RadioBackend):
    def __init__(self):
        self.process: Optional[subprocess.Popen] = None
        self._calib_process: Optional[subprocess.Popen] = None
        self.data_queue = queue.Queue()
        self._stop_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self.logger = logging.getLogger(__name__)

        self._offset_map = {}
        self._consecutive_oob = 0

    def _clear_queue(self) -> None:
        while not self.data_queue.empty():
            try:
                self.data_queue.get_nowait()
            except queue.Empty:
                break

    @staticmethod
    def normalize_gains(config: dict) -> Tuple[int, int, int]:
        rf_amp = 1 if config.get('rf_amp', config.get('rf_gain', 0)) else 0
        if_gain = max(0, min(40, int(round(config['if_gain'] / 8.0)) * 8))
        bb_gain = max(0, min(62, int(round(config['bb_gain'] / 2.0)) * 2))
        return rf_amp, if_gain, bb_gain

    def _parse_calibration_data(self, calib_data: bytes, start_mhz: int, stop_mhz: int) -> Optional[CalibrationPlan]:
        chunks_by_hz = {}
        idx = 0

        # HackRF Sweep Binary Format (-B mode)
        # Header (20 bytes):
        # [ 4 bytes] uint32_t = record_length (16 bytes for bounds + payload bytes)
        # [ 8 bytes] uint64_t = hz_low (Lower frequency bound in Hz)
        # [ 8 bytes] uint64_t = hz_high (Upper frequency bound in Hz)
        while idx + 20 <= len(calib_data):
            record_length, hz_low, hz_high = struct.unpack('<IQQ', calib_data[idx:idx + 20])
            idx += 20

            payload_len = record_length - 16
            if (
                payload_len <= 0
                or payload_len % 4 != 0
                or payload_len > MAX_PAYLOAD_BYTES
                or idx + payload_len > len(calib_data)
            ):
                self.logger.warning(
                    f"Invalid or incomplete calibration payload at idx {idx}: payload_len={payload_len}, remaining={len(calib_data) - idx}."
                )
                break

            payload = calib_data[idx:idx + payload_len]
            data_db = np.frombuffer(payload, dtype=np.float32)
            idx += payload_len

            if len(data_db) > 0:
                existing = chunks_by_hz.get(hz_low)
                if existing is None:
                    chunks_by_hz[hz_low] = {
                        'hz_low': hz_low,
                        'hz_high': hz_high,
                        'data_db': data_db,
                    }
                elif len(data_db) != len(existing['data_db']) or hz_high != existing['hz_high']:
                    self.logger.error(
                        f"Inconsistent duplicate calibration segment at {hz_low} Hz."
                    )
                    return None

        if not chunks_by_hz:
            self.logger.error("Calibration returned no valid data.")
            return None

        sorted_chunks = sorted(chunks_by_hz.values(), key=lambda x: x['hz_low'])

        # Verify contiguous sub-band coverage without gaps
        for i in range(len(sorted_chunks) - 1):
            if sorted_chunks[i]['hz_high'] != sorted_chunks[i + 1]['hz_low']:
                self.logger.error(
                    f"Calibration frequency gap detected: {sorted_chunks[i]['hz_high']} Hz -> {sorted_chunks[i + 1]['hz_low']} Hz."
                )
                return None

        req_start_hz = start_mhz * 1_000_000
        req_stop_hz = stop_mhz * 1_000_000
        if sorted_chunks[0]['hz_low'] > req_start_hz or sorted_chunks[-1]['hz_high'] < req_stop_hz:
            self.logger.error(
                f"Calibration span incomplete: got {sorted_chunks[0]['hz_low']}-{sorted_chunks[-1]['hz_high']} Hz, "
                f"expected at least {req_start_hz}-{req_stop_hz} Hz."
            )
            return None

        self._offset_map = {}
        current_idx = 0
        for c in sorted_chunks:
            self._offset_map[c['hz_low']] = current_idx
            current_idx += len(c['data_db'])

        actual_start = sorted_chunks[0]['hz_low'] // 1_000_000
        actual_stop = sorted_chunks[-1]['hz_high'] // 1_000_000
        self.logger.info(f"Backend Calibration OK: {actual_start}M-{actual_stop}M ({current_idx} bins mapped)")

        return CalibrationPlan(
            actual_start_mhz=actual_start,
            actual_stop_mhz=actual_stop,
            total_bins=current_idx,
        )

    @staticmethod
    def _terminate_process(proc: Optional[subprocess.Popen]) -> None:
        if not proc:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
        except OSError:
            pass

    def start_scan(self, config: dict) -> Optional[CalibrationPlan]:
        self._stop_event.clear()
        self._clear_queue()
        self._offset_map = {}
        self._consecutive_oob = 0

        rf_amp, if_gain, bb_gain = self.normalize_gains(config)
        base_cmd = [
            "hackrf_sweep",
            "-f", f"{config['start_freq']}:{config['stop_freq']}",
            "-w", str(config['bin_width']),
            "-a", str(rf_amp),
            "-l", str(if_gain),
            "-g", str(bb_gain),
            "-B",  # Binary mode
        ]

        calib_proc = None
        try:
            if self._stop_event.is_set():
                return None

            # A hackrf_sweep "one-shot" calibration dry-run
            calib_cmd = base_cmd + ["-1"]
            self.logger.info(f"Hardware calibration dry-run: {' '.join(calib_cmd)}")

            with self._proc_lock:
                if self._stop_event.is_set():
                    return None
                calib_proc = subprocess.Popen(
                    calib_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                self._calib_process = calib_proc

            calib_stdout, calib_stderr = calib_proc.communicate(timeout=15.0)
        except subprocess.TimeoutExpired:
            self._terminate_process(calib_proc)
            if not self._stop_event.is_set():
                self.logger.error("Backend calibration timed out.")
            return None
        except Exception as e:
            self._terminate_process(calib_proc)
            if not self._stop_event.is_set():
                self.logger.error(f"Failed to start HackRF calibration: {e}")
            return None
        finally:
            with self._proc_lock:
                if self._calib_process is calib_proc:
                    self._calib_process = None

        if self._stop_event.is_set():
            return None

        self.logger.debug(f"Calibration process returned with code: {calib_proc.returncode}")
        self.logger.debug(f"Calibration stdout length: {len(calib_stdout)} bytes")
        if calib_stderr:
            self.logger.debug(f"Calibration stderr: {calib_stderr.decode('utf-8', errors='ignore').strip()}")

        if calib_proc.returncode != 0:
            err_msg = calib_stderr.decode('utf-8', errors='ignore').strip()
            self.logger.error(f"Calibration sweep failed: {err_msg}")
            return None

        plan = self._parse_calibration_data(calib_stdout, config['start_freq'], config['stop_freq'])
        if not plan:
            return None

        # Interruptible wait to allow libusb interface release before reclaiming
        if self._stop_event.wait(timeout=1.0):
            return None

        try:
            self.logger.info(f"Starting continuous stream: {' '.join(base_cmd)}")
            with self._proc_lock:
                if self._stop_event.is_set():
                    return None
                self.process = subprocess.Popen(
                    base_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                proc = self.process

            self._reader_thread = threading.Thread(target=self._stream_reader, args=(proc,), daemon=True)
            self._stderr_thread = threading.Thread(target=self._stderr_reader, args=(proc,), daemon=True)
            self._reader_thread.start()
            self._stderr_thread.start()
            return plan
        except Exception as e:
            self.logger.error(f"Failed to start HackRF stream: {e}")
            self.stop_scan()
            return None

    def _read_exact(self, stream, size: int) -> Optional[bytes]:
        # Helper to ensure we pull exactly 'size' bytes from the unbuffered pipe
        data = bytearray()
        while len(data) < size:
            if self._stop_event.is_set():
                return None
            chunk = stream.read(size - len(data))
            if not chunk:
                return None
            data.extend(chunk)
        return bytes(data)

    def _stream_reader(self, proc: Optional[subprocess.Popen]):
        stream = proc.stdout if proc else None
        if not stream:
            return

        try:
            while not self._stop_event.is_set():
                header_bytes = self._read_exact(stream, 20)
                if not header_bytes:
                    break

                record_length, hz_low, hz_high = struct.unpack('<IQQ', header_bytes)
                payload_length = record_length - 16

                if payload_length <= 0 or payload_length % 4 != 0 or payload_length > MAX_PAYLOAD_BYTES:
                    self.logger.warning(f"Invalid stream payload length: {payload_length} bytes. Stopping reader.")
                    break

                payload = self._read_exact(stream, payload_length)
                if not payload:
                    break

                data_db = np.frombuffer(payload, dtype=np.float32)
                if len(data_db) > 0:
                    if self.data_queue.qsize() > 5000:
                        try:
                            self.data_queue.get_nowait()
                        except queue.Empty:
                            pass
                    self.data_queue.put({
                        'hz_low': hz_low,
                        'hz_high': hz_high,
                        'data_db': data_db,
                    })
        except Exception as e:
            self.logger.debug(f"Stream reader exit: {e}")
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _stderr_reader(self, proc: Optional[subprocess.Popen]):
        stream = proc.stderr if proc else None
        if not stream:
            return

        # way over-logging, this will stop the logs every single sweep
        try:
            for raw_line in iter(stream.readline, b''):
                line = raw_line.decode('utf-8', errors='ignore').strip()
                if not line:
                    continue
                if "total sweeps completed" in line:
                    continue
                if self._stop_event.is_set() or line.startswith(_BENIGN_STDERR_PREFIXES):
                    self.logger.debug(f"hackrf_sweep: {line}")
                else:
                    self.logger.warning(f"hackrf_sweep: {line}")
        except Exception as e:
            self.logger.debug(f"Stderr reader exit: {e}")
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def read_chunk(self, timeout: float = 1.0) -> Optional[SweepChunk]:
        start_time = time.monotonic()

        # Internal loop prevents CPU spinning on corrupted or ignored lines
        while not self._stop_event.is_set() and (time.monotonic() - start_time) < timeout:
            try:
                raw = self.data_queue.get(timeout=0.1)

                start_idx = self._offset_map.get(raw['hz_low'])
                if start_idx is not None:
                    self._consecutive_oob = 0
                    return SweepChunk(start_index=start_idx, data_db=raw['data_db'])
                else:
                    self._consecutive_oob += 1
                    if self._consecutive_oob < 10:
                        # Out of bounds data: heartbeat prevents false watchdog trigger
                        return SweepChunk(start_index=-1, data_db=np.array([]))
                    else:
                        self.logger.error("10 consecutive OOB chunks detected.")
                        return None
            except queue.Empty:
                continue

        return None

    def stop_scan(self) -> None:
        self._stop_event.set()

        with self._proc_lock:
            calib_proc = self._calib_process
            self._calib_process = None
            proc = self.process
            self.process = None

        self._terminate_process(calib_proc)
        self._terminate_process(proc)

        current = threading.current_thread()
        for thread in (self._reader_thread, self._stderr_thread):
            if thread and thread is not current and thread.is_alive():
                thread.join(timeout=1.0)
        self._reader_thread = None
        self._stderr_thread = None
        self._clear_queue()

    def reset_radio(self) -> bool:
        if self._stop_event.is_set():
            return False

        self.logger.info("Attempting software reset of HackRF.")
        try:
            reset_res = subprocess.run(["hackrf_spiflash", "-R"], capture_output=True, text=True, timeout=5.0)
            if reset_res.returncode == 0:
                if self._stop_event.wait(timeout=1.5):
                    return False
        except Exception as e:
            self.logger.debug(f"hackrf_spiflash -R skipped/failed: {e}")

        if self._stop_event.is_set():
            return False

        try:
            res = subprocess.run(["hackrf_info"], capture_output=True, text=True, timeout=3.0)
            return res.returncode == 0
        except Exception:
            return False
