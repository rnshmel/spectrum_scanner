import numpy as np
from typing import Optional

from scanner.radio.base import SweepChunk

class MaxHoldTracker:

    def __init__(self, total_bins: int, subscan_enabled: bool = False):
        self.subscan_enabled = subscan_enabled
        self.total_bins = total_bins
        
        # Initialize unvisited bins as NaN so unmeasured spectrum isn't mistaken for -1000 dB.
        self.main_array = np.full(self.total_bins, np.nan, dtype=np.float32)

        if self.subscan_enabled:
            self.subscan_array = np.full(self.total_bins, np.nan, dtype=np.float32)
        else:
            self.subscan_array = None

    def update(self, chunk: SweepChunk):
        start = chunk.start_index
        end = start + len(chunk.data_db)

        # Safety bounds check
        if end > self.total_bins:
            return

        np.fmax(self.main_array[start:end], chunk.data_db, out=self.main_array[start:end])

        if self.subscan_array is not None:
            np.fmax(self.subscan_array[start:end], chunk.data_db, out=self.subscan_array[start:end])

    def reset_subscan(self):
        if self.subscan_array is not None:
            self.subscan_array.fill(np.nan)

    def get_main_array(self) -> np.ndarray:
        return self.main_array

    def get_subscan_array(self) -> Optional[np.ndarray]:
        return self.subscan_array
