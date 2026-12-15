import json
import logging
import os
import numpy as np
from dataclasses import dataclass
from typing import Optional

@dataclass
class ScanData:
    start_freq_mhz: int
    stop_freq_mhz: int
    bin_width_hz: int
    timestamp: str
    data_db: np.ndarray

@dataclass
class DatHeader:
    filepath: str
    start_freq_mhz: float
    stop_freq_mhz: float
    bin_width_hz: int
    timestamp: str
    data_offset: int
    num_bins: int

# Reads .dat files produced by the SDR Scanner.
# Extracts the JSON metadata header and decodes the binary float32 payload.
class DatFileParser:
    @staticmethod
    def parse_header(filepath: str) -> Optional[DatHeader]:
        logger = logging.getLogger(__name__)
        try:
            with open(filepath, 'rb') as f:
                raw_line = f.readline()
                data_offset = f.tell()
                first_line = raw_line.decode('utf-8').strip()

                if not first_line.startswith('# METADATA: '):
                    logger.error(f"Invalid file format: Missing metadata header in {filepath}")
                    return None

                json_str = first_line.replace('# METADATA: ', '', 1)
                meta = json.loads(json_str)

                f.seek(0, os.SEEK_END)
                payload_bytes = f.tell() - data_offset
                if payload_bytes <= 0 or payload_bytes % 4 != 0:
                    logger.error(f"Invalid binary payload size ({payload_bytes} bytes) in {filepath}")
                    return None

                return DatHeader(
                    filepath=filepath,
                    start_freq_mhz=float(meta.get('start_freq_mhz', 0)),
                    stop_freq_mhz=float(meta.get('stop_freq_mhz', 0)),
                    bin_width_hz=int(meta.get('bin_width_hz', 0)),
                    timestamp=meta.get('timestamp', ''),
                    data_offset=data_offset,
                    num_bins=payload_bytes // 4,
                )
        except Exception as e:
            logger.error(f"Failed to index header {filepath}: {e}")
            return None

    @staticmethod
    def read_bin_slice(header: DatHeader, start_bin: int, end_bin: int) -> np.ndarray:
        s = max(0, min(int(start_bin), header.num_bins))
        e = max(s, min(int(end_bin), header.num_bins))
        if e <= s:
            return np.empty(0, dtype=np.float32)

        try:
            with open(header.filepath, 'rb') as f:
                f.seek(header.data_offset + s * 4)
                raw = f.read((e - s) * 4)
            usable = (len(raw) // 4) * 4
            if usable <= 0:
                return np.empty(0, dtype=np.float32)
            return np.frombuffer(raw[:usable], dtype=np.float32)
        except (OSError, ValueError) as exc:
            logging.getLogger(__name__).warning(
                f"Failed to read slice from {header.filepath}: {exc}"
            )
            return np.empty(0, dtype=np.float32)

    @staticmethod
    def parse(filepath: str) -> Optional[ScanData]:
        logger = logging.getLogger(__name__)
        
        try:
            with open(filepath, 'rb') as f:
                # Use readline()
                # Note: this means metadata must be seperated from data via a newline
                first_line = f.readline().decode('utf-8').strip()
                
                if not first_line.startswith('# METADATA: '):
                    logger.error(f"Invalid file format: Missing metadata header in {filepath}")
                    return None
                
                json_str = first_line.replace('# METADATA: ', '')
                meta = json.loads(json_str)
                
                # Read the rest as raw bytes
                raw_bytes = f.read()
                data_array = np.frombuffer(raw_bytes, dtype=np.float32)
                
                return ScanData(
                    start_freq_mhz=meta.get('start_freq_mhz', 0),
                    stop_freq_mhz=meta.get('stop_freq_mhz', 0),
                    bin_width_hz=meta.get('bin_width_hz', 0),
                    timestamp=meta.get('timestamp', ''),
                    data_db=data_array
                )
                
        except Exception as e:
            logger.error(f"Failed to parse {filepath}: {e}")
            return None
