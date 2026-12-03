#!/usr/bin/env python3
"""Roll slowly forward and stop as soon as the Hailo sees a bottle.

DRIVES ALL FOUR MOTORS. Needs motor power and floor space: clear path, nothing fragile,
hand near the battery T-plug. Run through the wrapper (it pulls the PWM pins down after):

    bash tests/run.sh tests/roll_to_bottle.py [duty] [max_metres]     (defaults 0.25, 2.0)

Stops on the FIRST of:
  - a bottle in either camera for CONFIRM consecutive inference rounds  -> success
  - any object both cameras see closer than MIN_RANGE_M (stereo range)   -> obstacle
  - max_metres travelled (front encoders, 100 mm wheels, 800 counts/turn)
  - MAX_S seconds
  - the inference thread going quiet for WATCHDOG_S (watchdog thread)
  - Ctrl-C / any error (motors off in finally; run.sh then pulls the pins down)

Straight-line correction: a 50 Hz loop compares total left vs right encoder counts since
the start and trims the duty (left down / right up, or the reverse) by KP per count of
difference, capped at TRIM_MAX. Holding the cumulative difference at zero keeps the
heading straight. Before this, Dec 3 2026: the left wheels ran ~4% ahead (l_f 2663 vs
r_f 2545 over 1.04 m) and the robot veered right.
The live stream with boxes stays at http://robot.local:8000/ while it runs.
"""
import _thread
import math
import sys
import threading
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice, PWMOutputDevice

import cam_detect
import stereo_range

# Pin map (BCM) per the MASTER PIN TABLE in chassis_v3.scad; same as encoder_rev_test.py.
MOTORS = {
    "mtr_r_f": {"pwm": 19, "dir": 24, "enc_a": 5,  "forward_dir": 1},
    "mtr_r_b": {"pwm": 18, "dir": 23, "enc_a": 25, "forward_dir": 1},
    "mtr_l_f": {"pwm": 13, "dir": 27, "enc_a": 20, "forward_dir": 0},
    "mtr_l_b": {"pwm": 12, "dir": 17, "enc_a": 16, "forward_dir": 0},
}
PWM_FREQ = 1000
COUNTS_PER_REV = 800
WHEEL_CIRC_M = math.pi * 0.100      # WHEEL_D = 100 in chassis_v3.scad

DUTY = float(sys.argv[1]) if len(sys.argv) > 1 else 0.25
MAX_M = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
THRESH = 0.4
CONFIRM = 3          # consecutive rounds with a bottle before stopping
MIN_RANGE_M = 0.5    # stereo obstacle stop
MAX_S = 20
WATCHDOG_S = 0.5
KP = 0.001           # duty per count of (left - right) per-wheel difference
TRIM_MAX = 0.08      # max duty trim each way
LEFT = ("mtr_l_f", "mtr_l_b")
RIGHT = ("mtr_r_f", "mtr_r_b")

if not 0 < DUTY <= 0.5:
    sys.exit("duty must be in (0, 0.5] for this test")

pwms, counts, pwm_by = [], {}, {}
dirs, encs = [], []
for name, p in MOTORS.items():
    d = DigitalOutputDevice(p["dir"], initial_value=bool(p["forward_dir"]))
    pwm = PWMOutputDevice(p["pwm"], frequency=PWM_FREQ, initial_value=0)
    enc = DigitalInputDevice(p["enc_a"])
    counts[name] = 0

    def tick(n=name):
        counts[n] += 1
    enc.when_activated = tick
    dirs.append(d)
    pwms.append(pwm)
    pwm_by[name] = pwm
    encs.append(enc)

stop_lock = threading.Lock()
state = {"moving": False, "done": False, "why": None, "t0": None,
         "last_report": time.time(), "streak": 0, "max_err": 0.0, "trim": 0.0}


def side_error():
    """Per-wheel average count difference, left minus right (+ = left ahead)."""
    return (sum(counts[n] for n in LEFT) - sum(counts[n] for n in RIGHT)) / 2


def balance():
    while not state["done"]:
        if state["moving"]:
            e = side_error()
            trim = max(-TRIM_MAX, min(TRIM_MAX, KP * e))
            with stop_lock:
                if state["moving"]:
                    for n in LEFT:
                        pwm_by[n].value = DUTY - trim
                    for n in RIGHT:
                        pwm_by[n].value = DUTY + trim
            state["trim"] = trim
            state["max_err"] = max(state["max_err"], abs(e))
        time.sleep(0.02)


def travelled_m():
    front = max(counts["mtr_r_f"], counts["mtr_l_f"])
    return front / COUNTS_PER_REV * WHEEL_CIRC_M


def stop(why):
    with stop_lock:
        for pwm in pwms:
            pwm.value = 0
        if not state["done"]:
            state["done"] = True
            state["moving"] = False
            state["why"] = why
            print(f"\nSTOP: {why}  (travelled {travelled_m():.2f} m)", flush=True)
            _thread.interrupt_main()


def go():
    with stop_lock:
        if state["done"]:
            return
        for pwm in pwms:
            pwm.value = DUTY
        state["moving"] = True
        state["t0"] = time.time()
    print(f"ROLLING forward at duty {DUTY} (max {MAX_M} m / {MAX_S} s)", flush=True)


def report(dets):
    state["last_report"] = time.time()
    if state["done"]:
        return
    if not state["moving"]:
        go()
        return
    bottles = [d for side in (0, 1) for d in dets[side] if d[0] == "bottle"]
    state["streak"] = state["streak"] + 1 if bottles else 0
    if state["streak"] >= CONFIRM:
        rng = [stereo_range.distance(d, d0) for lab, _, _, d, _ in stereo_range.match(dets)
               if lab == "bottle"]
        where = f", stereo range {min(rng):.2f} m" if rng else " (one camera only, no range)"
        stop(f"BOTTLE detected{where}")
        return
    for lab, _, _, d, _ in stereo_range.match(dets):
        z = stereo_range.distance(d, d0)
        if z < MIN_RANGE_M:
            stop(f"obstacle: {lab} at {z:.2f} m")
            return
    if travelled_m() >= MAX_M:
        stop(f"max distance {MAX_M} m reached, no bottle")
    elif time.time() - state["t0"] > MAX_S:
        stop(f"time limit {MAX_S} s, no bottle")


def watchdog():
    while not state["done"]:
        if state["moving"] and time.time() - state["last_report"] > WATCHDOG_S:
            stop("WATCHDOG: detection stalled")
        time.sleep(0.05)


d0 = stereo_range.load_cal() or 0.0
threading.Thread(target=watchdog, daemon=True).start()
threading.Thread(target=balance, daemon=True).start()
print("Starting cameras + Hailo; the robot moves as soon as detection is running.")
try:
    cam_detect.run(thresh=THRESH, report=report, period=0)
finally:
    for pwm in pwms:
        pwm.value = 0
    for dev in pwms + dirs + encs:
        dev.close()
    print(f"Motors off. Encoders: {counts}", flush=True)
    mm = lambda c: c / COUNTS_PER_REV * WHEEL_CIRC_M * 1000
    print(f"Left-right difference: final {side_error():+.0f} counts "
          f"({mm(side_error()):+.0f} mm), worst while driving {state['max_err']:.0f} counts "
          f"({mm(state['max_err']):.0f} mm), last trim {state['trim']:+.3f}", flush=True)
