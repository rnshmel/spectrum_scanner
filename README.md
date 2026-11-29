# SDR Survey and Analysis Suite

*Version 2.0.0*

A graphical Software Defined Radio (SDR) survey tool designed for long-duration RF monitoring and post-scan analysis.

Built with **Python 3**, **PyQt6**, **NumPy**, and **SciPy**, this suite separates hardware acquisition from post-processing to improve stability during long sweeps.

## Architecture Overview

The suite is divided into two applications:

1. **Spectrum Scanner (`spectrum_scanner.py`)**: An acquisition-focused UI that wraps SDR libraries within a QThread orchestrator. It parses data streams directly into NumPy arrays and is robust enough for long-running scans.
2. **Scan Viewer (`scan_viewer.py`)**: A PyQtGraph-based analysis environment for post-processing large `.dat` files with tunable DSP filters, peak extraction, and spectrograms.

TODO:
* Add support for RTL-SDR
* Add support for B-series USRPs

## Key Features

### Acquisition (Scanner)
* **Atomic Checkpointing**: Utilizes OS-level file replacement (`.tmp` to `.dat`) to prevent data corruption during unexpected errors in scanning.
* **Hardware Watchdog**: Monitors the SDR data stream for stalls, automatically attempting software resets of the SDR subprocess to maintain scan continuity.
* **Subscans**: Segments sweeps into discrete time intervals while simultaneously maintaining a cumulative main max-hold file.

### Analysis (Viewer)
* **DSP Pipeline**: Apply Moving Average or Gaussian smoothing, and calculate sliding-median noise floors across the FFT bin array.
* **Automated Peak Extraction**: Leverages SciPy's `find_peaks` to isolate signals based on Prominence, Separation (Distance), and Width thresholds.
* **Headless Bulk Ingest**: Batch process raw scan files using active DSP parameters, extracting structured peak data directly to CSV without GUI rendering overhead.
* **Temporal Spectrogram**: Render sequential subscan directories into a waterfall plot for long time-domain observation.

## Installation

**1. Install System Dependencies (SDR Drivers and Qt6 Runtime)**
Ensure you have the HackRF host tools (and on Debian/Ubuntu/Xubuntu, `python3-venv` plus Qt6 XCB/OpenGL runtime libraries) installed:
```bash
# Ubuntu/Debian
sudo apt-get update
sudo apt-get install hackrf
```
*`./setup.sh` checks for Python 3.10+, required Linux Qt6 libraries, and optional SDR tools (printing the exact `apt install` command if anything is missing).*

**2. Setup Python Environment**
```bash
git clone https://github.com/rnshmel/spectrum_scanner/
cd spectrum_scanner

# Create .venv and install Python dependencies
./setup.sh
```
Common `setup.sh` options:
- `-c`, `--clean`: Remove existing `.venv` and perform a clean install.
- `-h`, `--help`: Show usage and available options.

## Usage

The repository separates environment provisioning (`setup.sh`) from execution (`run.sh`), which activates `.venv` and sets `PYTHONPATH` automatically (the `.py` extension is optional; pass `-v` for debug logging).

**Launch the Acquisition Scanner:**
```bash
./run.sh spectrum_scanner
```

**Launch the Analysis Viewer:**
```bash
./run.sh scan_viewer
```

## Extensibility
The scanner backend is built on an abstract `RadioBackend` class to allow support for multiple SDRs. Adding additional radios is an ongoing project.

---
### License

This project is licensed under the MIT License. See the LICENSE file for details.

**Author:** **Richard N Shmel** | Electrical Engineer
* [RNS Tech Solutions LLC](https://www.rnstechsolutions.com/)
* [LinkedIn](https://www.linkedin.com/in/richard-shmel)
* [GitHub](https://github.com/rnshmel)
