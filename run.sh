#!/bin/bash

# This ensures the script works regardless of where it is called from
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )"

# Change to the script's directory so all relative paths work
cd "$SCRIPT_DIR"

VENV_DIR=".venv"
APPS_DIR="apps"

# Function to show help
show_help() {
    echo "Usage: ./run.sh [OPTIONS] <APP_NAME>"
    echo ""
    echo "Arguments:"
    echo "  APP_NAME    The name of the python script in '$APPS_DIR/' to run."
    echo "              (e.g., 'spectrum_scanner.py', 'scan_viewer.py')"
    echo ""
    echo "Options:"
    echo "  -h, --help  Show this help message."
    echo "  -v          Enable verbose (debug) logging."
    echo ""
    echo "Available Apps:"
    if [ -d "$APPS_DIR" ]; then
        ls "$APPS_DIR"/*.py 2>/dev/null | xargs -n 1 basename | sed 's/^/  - /' || echo "  (No python apps found in $APPS_DIR)"
    else
        echo "  (No apps directory found)"
    fi
}

# Warn if optional radio-specific tools or shared libraries are missing
check_sdr_dependencies() {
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
TARGET_APP=""
PYTHON_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            show_help
            exit 0
            ;;
        -v)
            PYTHON_ARGS+=("--verbose")
            shift
            ;;
        -*)
            echo "Error: Unknown option '$1'"
            show_help
            exit 1
            ;;
        *)
            if [ -z "$TARGET_APP" ]; then
                TARGET_APP="$1"
                shift
            else
                echo "Error: Multiple apps specified."
                show_help
                exit 1
            fi
            ;;
    esac
done

if [ -z "$TARGET_APP" ]; then
    echo "Error: No app specified."
    show_help
    exit 1
fi

TARGET_PATH="$APPS_DIR/$TARGET_APP"

# Handle case where user omits .py extension
if [ ! -f "$TARGET_PATH" ] && [ -f "${TARGET_PATH}.py" ]; then
    TARGET_PATH="${TARGET_PATH}.py"
fi

if [ ! -f "$TARGET_PATH" ]; then
    echo "Error: Could not find app '$TARGET_APP' in '$APPS_DIR/'"
    show_help
    exit 1
fi

if [ ! -d "$VENV_DIR" ]; then
    echo "Error: Virtual environment ($VENV_DIR) not found."
    echo "Please run './setup.sh' first to set up the environment."
    exit 1
fi

if [ "$TARGET_PATH" = "$APPS_DIR/spectrum_scanner.py" ]; then
    check_sdr_dependencies
fi

source "$VENV_DIR/bin/activate"

if [ ${#PYTHON_ARGS[@]} -gt 0 ]; then
    echo "--- Launching $TARGET_APP ${PYTHON_ARGS[*]} ---"
else
    echo "--- Launching $TARGET_APP ---"
fi

export PYTHONPATH="$SCRIPT_DIR/src:$PYTHONPATH"

python "$TARGET_PATH" "${PYTHON_ARGS[@]}"
