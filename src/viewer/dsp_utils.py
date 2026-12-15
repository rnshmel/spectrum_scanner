import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.signal import find_peaks
from scipy.ndimage import median_filter, uniform_filter1d

# Reusable DSP filtering operations for spectrum arrays.
class SpectrumFilters:
    
    @staticmethod
    def apply_moving_average(data: np.ndarray, window_len: int) -> np.ndarray:
        if window_len < 3: return data
        return uniform_filter1d(data, size=window_len, mode='nearest')

    @staticmethod
    def apply_gaussian(data: np.ndarray, window_len: int) -> np.ndarray:
        if window_len < 3: return data
        pad_size = window_len // 2
        padded = np.pad(data, (pad_size, pad_size), mode='edge')
        sigma = (window_len - 1) / 6.0
        x = np.arange(-pad_size, pad_size + 1)
        kernel = np.exp(-0.5 * (x / sigma) ** 2)
        kernel /= kernel.sum()
        if np.issubdtype(data.dtype, np.floating):
            kernel = kernel.astype(data.dtype, copy=False)
        return np.convolve(padded, kernel, mode='valid')

    @staticmethod
    def apply_sliding_median(data: np.ndarray, window_len: int, overlap_percent: float = 0.90) -> np.ndarray:
        if len(data) == 0:
            return data

        window_len = min(window_len, len(data))
        if window_len < 3:
            return data
            
        # Standard scipy median_filter scales poorly with large windows.
        if window_len < 100:
            return median_filter(data, size=window_len, mode='reflect')

        overlap = max(0.0, min(0.99, overlap_percent))
        step_size = max(1, int(window_len * (1.0 - overlap)))

        windows = sliding_window_view(data, window_shape=window_len)[::step_size]
        medians = np.median(windows, axis=1)

        x_centers = np.arange(len(medians)) * step_size + (window_len // 2)
        x_all = np.arange(len(data))

        fast_baseline = np.interp(x_all, x_centers, medians)
        
        return fast_baseline

    @staticmethod
    def find_spectrum_peaks(data: np.ndarray, height_thresh=None, prominence: float = 3.0, distance: int = 10, width: int = 3):
        peaks, properties = find_peaks(data, height=height_thresh, prominence=prominence, distance=distance, width=width)
        return peaks, properties


def downsample_peak(x_arr: np.ndarray, y_arr: np.ndarray, max_points: int):
    """Vectorized min/max bucket peak downsampling returning (out_x, out_y, ds, stx, n)."""
    total = len(y_arr)
    if total == 0 or total <= max_points:
        return x_arr, y_arr, 1, 0, total

    num_buckets = max(1, int(max_points) // 2)
    ds = max(1, total // num_buckets)
    if ds <= 1:
        return x_arr, y_arr, 1, 0, total

    n = total // ds
    stx = ds // 2
    x_centers = x_arr[stx : n * ds : ds]
    out_x = np.repeat(x_centers, 2)

    y_reshaped = y_arr[:n * ds].reshape((n, ds))
    out_y = np.empty(n * 2, dtype=y_arr.dtype)
    out_y[0::2] = y_reshaped.max(axis=1)
    out_y[1::2] = y_reshaped.min(axis=1)
    return out_x, out_y, ds, stx, n
