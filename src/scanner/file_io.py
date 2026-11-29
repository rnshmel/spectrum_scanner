import os
import json
import logging
import numpy as np
from typing import Dict, Any, List


# Writes data to a temporary file first, then uses an OS-level atomic
# to safely overwrite the target file. This prevents losing the whole
# scan if something crashes.
class AtomicSaver:

    def __init__(self, save_dir: str, base_filename: str):
        self.logger = logging.getLogger(__name__)
        self.save_dir = save_dir
        self.base_filename = self.normalize_base(base_filename)

        # Ensure the output directory exists
        if not os.path.exists(self.save_dir):
            os.makedirs(self.save_dir)
            self.logger.info(f"Created save directory: {self.save_dir}")

    @staticmethod
    def normalize_base(base_filename: str) -> str:
        base = base_filename.strip()
        if base.endswith('.dat'):
            base = base[:-4]
        return base

    @classmethod
    def find_existing_outputs(cls, save_dir: str, base_filename: str) -> List[str]:
        base = cls.normalize_base(base_filename)
        if not base or not os.path.isdir(save_dir):
            return []

        matches = []
        main_name = f"{base}.dat"
        for fname in sorted(os.listdir(save_dir)):
            if fname == main_name:
                matches.append(os.path.join(save_dir, fname))
            elif fname.endswith('.dat'):
                stem = fname[:-4]
                parts = stem.rsplit('_', 1)
                if len(parts) == 2 and parts[0] == base and parts[1].isdigit():
                    matches.append(os.path.join(save_dir, fname))
        return matches

    @classmethod
    def clear_existing_subscans(cls, save_dir: str, base_filename: str) -> None:
        base = cls.normalize_base(base_filename)
        if not base or not os.path.isdir(save_dir):
            return

        logger = logging.getLogger(__name__)
        for fname in os.listdir(save_dir):
            if fname.endswith('.dat'):
                stem = fname[:-4]
            elif fname.endswith('.dat.tmp'):
                stem = fname[:-8]
            else:
                continue

            parts = stem.rsplit('_', 1)
            if len(parts) == 2 and parts[0] == base and parts[1].isdigit():
                path = os.path.join(save_dir, fname)
                try:
                    os.remove(path)
                    logger.info(f"Cleared stale subscan file: {path}")
                except OSError as e:
                    logger.warning(f"Failed to clear stale subscan {path}: {e}")

    def save_main(self, array: np.ndarray, metadata: Dict[str, Any]):
        file_path = os.path.join(self.save_dir, f"{self.base_filename}.dat")
        self._atomic_write(file_path, array, metadata)

    def save_subscan(self, array: np.ndarray, subscan_count: int, metadata: Dict[str, Any]):
        file_path = os.path.join(self.save_dir, f"{self.base_filename}_{subscan_count}.dat")
        self._atomic_write(file_path, array, metadata)

    def remove_subscan(self, subscan_count: int) -> None:
        file_path = os.path.join(self.save_dir, f"{self.base_filename}_{subscan_count}.dat")
        tmp_path = f"{file_path}.tmp"
        for path in (file_path, tmp_path):
            if os.path.exists(path):
                try:
                    os.remove(path)
                    self.logger.info(f"Removed partial subscan file: {path}")
                except OSError as e:
                    self.logger.warning(f"Failed to remove partial subscan {path}: {e}")

    def _atomic_write(self, target_filepath: str, array: np.ndarray, metadata: Dict[str, Any]):
        nan_mask = np.isnan(array)
        if nan_mask.any():
            if nan_mask.all():
                self.logger.warning(f"Skipping save for {target_filepath}: no sweep data collected yet.")
                return
            min_val = np.nanmin(array)
            out_array = np.where(nan_mask, min_val, array).astype(np.float32, copy=False)
        else:
            out_array = array.astype(np.float32, copy=False)

        # Create a temporary file path
        tmp_filepath = f"{target_filepath}.tmp"

        try:
            # Write metadata as a JSON string on the first line, encoded to bytes
            with open(tmp_filepath, 'wb') as f:
                header = f"# METADATA: {json.dumps(metadata)}\n"
                f.write(header.encode('utf-8'))

                f.write(out_array.tobytes())

            # Replaces target_filepath with tmp_filepath
            os.replace(tmp_filepath, target_filepath)

            self.logger.debug(f"Saved: {target_filepath}")

        except Exception as e:
            self.logger.error(f"Failed to save {target_filepath}: {e}")

            # Try to clean up the orphaned .tmp file if the write failed midway
            if os.path.exists(tmp_filepath):
                try:
                    os.remove(tmp_filepath)
                except OSError:
                    pass
