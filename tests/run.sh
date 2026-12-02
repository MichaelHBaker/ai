#!/usr/bin/env bash
# Run a motor test and ALWAYS pull the MDD10A PWM pins down afterwards.
#
#   bash tests/run.sh tests/encoder_rev_test.py [args...]
#
# Why: when Python exits, gpiozero/lgpio release GPIO 12/13/18/19 to input with NO pull,
# so the MDD10A PWM inputs float while motor power may still be on (OPEN_ITEMS item 1).
# A script can't fix that itself - it is dead by then. This wrapper is a separate process
# that outlives the test, so it can pull the pins down on every exit path it survives:
# normal exit, crash, Ctrl-C (SIGINT), SSH drop (SIGHUP), kill (SIGTERM).
# NOT covered: SIGKILL of this wrapper, Pi power loss, breakout off the Pi.
# Only hardware pull-down resistors cover those.

set -u

PWM_PINS="12 13 18 19"

pull_down() {
    trap - EXIT INT HUP TERM
    for p in $PWM_PINS; do
        pinctrl set "$p" ip pd >/dev/null 2>&1
    done
    # Report afterwards; output may fail if the terminal is gone (SSH drop) - harmless.
    {
        echo "--- run.sh: PWM pins pulled down ---"
        pinctrl get 12,13,18,19
    } 2>/dev/null
}

# Bash defers these until the foreground python has exited, so the pull-down
# always happens AFTER gpiozero has released the pins, never before.
trap pull_down EXIT
trap 'exit 130' INT
trap 'exit 129' HUP
trap 'exit 143' TERM

if [ $# -eq 0 ]; then
    echo "usage: bash tests/run.sh tests/<test>.py [args...]" >&2
    exit 2
fi

# Prefer the repo venv; fall back to whatever python3 is on PATH.
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY=python3

"$PY" "$@"
exit $?
