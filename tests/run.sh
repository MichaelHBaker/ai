#!/usr/bin/env bash
# Run a motor test with the MDD10A PWM pins pulled down and checked LOW before it starts,
# and ALWAYS pulled down afterwards. This replaces the manual `pinctrl get 12,13,18,19`
# check in the safe power-up order: if any PWM pin will not read lo with its pull-down
# on, something is driving it high (wiring fault) and the test is not started.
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

# Pre-check: pull the PWM pins down and confirm each reads lo before any test runs.
for p in $PWM_PINS; do
    pinctrl set "$p" ip pd
done
STATE="$(pinctrl get 12,13,18,19)"
echo "--- run.sh: PWM pins before start ---"
echo "$STATE"
if [ "$(echo "$STATE" | grep -c '| lo')" -ne 4 ]; then
    echo "run.sh: ABORT - a PWM pin is not lo with its pull-down on (something is driving" >&2
    echo "it high). Unplug the MDD10A feeds and check the PWM wiring before testing." >&2
    exit 3
fi
echo "--- all four lo, starting test ---"

"$PY" "$@"
exit $?
