#!/usr/bin/env bash
set -euo pipefail

DISPLAY_NUM=":99"
XVFB_PID=""
WM_PID=""

cleanup() {
    if [ -n "${WM_PID}" ]; then
        kill "${WM_PID}" 2>/dev/null || true
    fi
    if [ -n "${XVFB_PID}" ]; then
        kill "${XVFB_PID}" 2>/dev/null || true
    fi
}
trap cleanup EXIT

Xvfb "${DISPLAY_NUM}" -screen 0 1280x720x24 -ac \
    +extension XTEST +extension RANDR +extension XFIXES +extension MIT-SCREEN-SAVER \
    >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

for _ in $(seq 1 50); do
    if [ -S "/tmp/.X11-unix/X99" ]; then
        break
    fi
    sleep 0.1
done

export DISPLAY="${DISPLAY_NUM}"
export LANG="${LANG:-C.UTF-8}"
export LC_ALL="${LC_ALL:-C.UTF-8}"
if [ -d /usr/share/X11/locale ]; then
    export XLOCALEDIR="${XLOCALEDIR:-/usr/share/X11/locale}"
fi
export PYTHONPATH="/app:${PYTHONPATH:-}"

dbus-run-session -- bash -c '
    openbox >/tmp/openbox.log 2>&1 &
    WM_PID=$!
    trap "kill ${WM_PID} 2>/dev/null || true" EXIT
    sleep 0.5
    python -m pytest -v tests/linux/test_linux_x11_unit.py tests/linux/test_linux_x11_live.py "$@"
' -- "$@"
