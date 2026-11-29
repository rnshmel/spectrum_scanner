#!/bin/bash

# This ensures the script works regardless of where it is called from
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"

# Change to the script's directory so all relative paths work
cd "$SCRIPT_DIR"

VENV_DIR=".venv"
REQ_FILE="requirements.txt"

# Function to show help
show_help() {
    echo "Usage: ./setup.sh [OPTIONS]"
    echo ""
    echo "Options:"
    echo "  -h, --help      Show this help message and exit."
    echo "  -c, --clean     Clean install of the virtual environment (removes existing '$VENV_DIR')."
    echo "  -w, --wsl       Install extra dependencies required for WSL / Qt (TBD)."
}

# Check optional radio-specific tools and shared libraries
check_sdr_dependencies() {
    echo "--- Checking optional SDR / radio-specific dependencies ---"

    # Format: "SDR Name:check_type:target:apt_package"
    # check_type: 'cmd' checks PATH via command -v; 'lib' checks ldconfig -p
    # TODO: Add entries for future supported SDRs (e.g., RTL-SDR, B-series USRP)
    local SDR_DEPS=(
        "HackRF:cmd:hackrf_sweep:hackrf"
    )

    local ldconfig_cmd=""
    local ld_cache=""
    if [[ "$(uname -s)" == "Linux" ]]; then
        ldconfig_cmd="$(command -v ldconfig || command -v /sbin/ldconfig || command -v /usr/sbin/ldconfig || true)"
        if [ -n "$ldconfig_cmd" ]; then
            ld_cache="$("$ldconfig_cmd" -p 2>/dev/null)"
        fi
    fi

    for entry in "${SDR_DEPS[@]}"; do
        local sdr_name check_type target apt_pkg
        IFS=':' read -r sdr_name check_type target apt_pkg <<< "$entry"

        local found=true
        if [ "$check_type" = "cmd" ]; then
            if ! command -v "$target" &> /dev/null; then
                found=false
            fi
        elif [ "$check_type" = "lib" ]; then
            if [ -n "$ld_cache" ] && ! grep -q "$target" <<< "$ld_cache"; then
                found=false
            fi
        fi

        if [ "$found" = false ]; then
            echo "Warning: Optional $sdr_name dependency '$target' not found."
            echo "         Scanning with $sdr_name will not work until it is installed."
            if [ -n "$apt_pkg" ]; then
                echo "         On Debian/Ubuntu/Xubuntu systems, install it with:"
                echo "           sudo apt install $apt_pkg"
            fi
        fi
    done
}

# Argument Parsing
CLEAN=false
WSL=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            show_help
            exit 0
            ;;
        -c|--clean)
            CLEAN=true
            shift
            ;;
        -w|--wsl)
            WSL=true
            shift
            ;;
        *)
            echo "Error: Unknown option '$1'"
            show_help
            exit 1
            ;;
    esac
done

# Clean existing environment if requested
if [ "$CLEAN" = true ]; then
    if [ -d "$VENV_DIR" ]; then
        echo "--- Removing existing virtual environment ($VENV_DIR) ---"
        rm -rf "$VENV_DIR"
    fi
fi

# Install extra WSL dependencies if requested
if [ "$WSL" = true ]; then
    echo "--- Installing extra WSL dependencies for Qt (TBD) ---"
    # TODO: Add WSL/Qt system or python dependencies here
fi

# Check or create virtual environment
if [ -d "$VENV_DIR" ]; then
    echo "--- Virtual environment ($VENV_DIR) already exists. ---"
    check_sdr_dependencies
    exit 0
else
    # Select Python interpreter
    PREFERRED_VERSIONS=("python3.13" "python3.12" "python3.11" "python3.10" "python3")
    PYTHON_CMD=""

    for ver in "${PREFERRED_VERSIONS[@]}"; do
        if command -v "$ver" &> /dev/null && "$ver" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" &> /dev/null; then
            PYTHON_CMD="$ver"
            echo "--- Selected Python interpreter: $PYTHON_CMD ---"
            break
        fi
    done

    if [ -z "$PYTHON_CMD" ]; then
        echo "Error: Could not find a valid Python 3.10+ interpreter."
        exit 1
    fi

    echo "--- Checking system dependencies (venv and Qt6 libraries) ---"
    MISSING_PKGS=()

    if ! "$PYTHON_CMD" -c "import venv, ensurepip" &> /dev/null; then
        MISSING_PKGS+=("${PYTHON_CMD}-venv")
    fi

    if [[ "$(uname -s)" == "Linux" ]]; then
        LDCONFIG_CMD="$(command -v ldconfig || command -v /sbin/ldconfig || command -v /usr/sbin/ldconfig || true)"
        if [ -n "$LDCONFIG_CMD" ]; then
            LD_CACHE="$("$LDCONFIG_CMD" -p 2>/dev/null)"
            QT_SYS_LIBS=(
                "libxcb-cursor.so.0:libxcb-cursor0"
                "libxkbcommon-x11.so.0:libxkbcommon-x11-0"
                "libxcb-icccm.so.4:libxcb-icccm4"
                "libxcb-image.so.0:libxcb-image0"
                "libxcb-keysyms.so.1:libxcb-keysyms1"
                "libxcb-render-util.so.0:libxcb-render-util0"
                "libxcb-xkb.so.1:libxcb-xkb1"
                "libGL.so.1:libgl1"
                "libEGL.so.1:libegl1"
            )
            for entry in "${QT_SYS_LIBS[@]}"; do
                lib_name="${entry%%:*}"
                pkg_name="${entry##*:}"
                if ! grep -q "$lib_name" <<< "$LD_CACHE"; then
                    MISSING_PKGS+=("$pkg_name")
                fi
            done
        fi
    fi

    if [ ${#MISSING_PKGS[@]} -gt 0 ]; then
        echo "Error: Missing required system dependencies: ${MISSING_PKGS[*]}"
        echo "On Debian/Ubuntu/Xubuntu systems, install them manually:"
        echo "  sudo apt install ${MISSING_PKGS[*]}"
        exit 1
    fi

    echo "--- Creating new virtual environment ($VENV_DIR) ---"
    # If the creation fails we need to clean up the partially created directory
    if ! "$PYTHON_CMD" -m venv "$VENV_DIR"; then
        echo "Error: Failed to create venv using $PYTHON_CMD. Cleaning up."
        rm -rf "$VENV_DIR"
        exit 1
    fi

    source "$VENV_DIR/bin/activate"

    echo "--- Upgrading pip and build tools ---"
    if ! pip install --upgrade pip setuptools wheel; then
        echo "Error: Pip upgrade failed. Cleaning up."
        deactivate
        rm -rf "$VENV_DIR"
        exit 1
    fi

    if [ -f "$REQ_FILE" ]; then
        echo "--- Installing dependencies from $REQ_FILE ---"
        if ! pip install -r "$REQ_FILE"; then
            echo "Error: Dependency installation failed. Cleaning up."
            deactivate
            rm -rf "$VENV_DIR"
            exit 1
        fi
    else
        echo "Warning: $REQ_FILE not found in $SCRIPT_DIR"
    fi
fi

check_sdr_dependencies
