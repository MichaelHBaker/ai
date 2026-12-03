#!/usr/bin/env python3
"""Find a bottle, steer to it, and stop with the robot's front GAP inches from it.

DRIVES ALL FOUR MOTORS. Floor, clear path, hand near the battery T-plug. Run via wrapper:

    bash tests/run.sh tests/approach_bottle.py FRONT_IN [GAP_IN] [DUTY]

  FRONT_IN  how far the robot's front-most part sticks out AHEAD of the camera lens
            plane, in inches (negative if the lenses are the front-most part)
  GAP_IN    wanted gap, robot front to bottle front (default 2)
  DUTY      base motor duty (default 0.25)

Phases:
  SEARCH  roll straight (per-wheel encoder balance) until a bottle is seen CONFIRM rounds
  TRACK   steer toward the bottle's bearing (left/right duty split), stereo-range it
          every round; hand off when the median of the last 3 ranges <= HANDOFF_M.
          Each range is tagged with the encoder travel at its frame's CAPTURE time and
          the distance driven since is subtracted: without this the hand-off range was
          ~0.12 s old and the robot stopped ~1.4 in short (Dec 3 2026: 0.6 in gap for a
          2 in target, while stereo itself read 0.45 m at a taped 0.457 m).
          Why hand off: at a few cm the bottle leaves both cameras' view (the lenses are
          75 mm either side of centre) and the detector cannot range it.
  BLIND   drive straight the remaining distance on the encoders, minus the measured
          coast, then stop.
Safeties: max total travel, time limit, bottle lost while tracking, detection watchdog,
Ctrl-C / error -> motors off (and run.sh pulls the PWM pins down after).
Camera 0 = robot RIGHT, camera 1 = robot LEFT; bearing + = robot right.
"""
import _thread
import bisect
import collections
import math
import signal
import statistics
import sys
import threading
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice, PWMOutputDevice

import cam_detect
import stereo_range

MOTORS = {   # BCM, per the MASTER PIN TABLE in chassis_v3.scad (same as encoder_rev_test)
    "mtr_r_f": {"pwm": 19, "dir": 24, "enc_a": 5,  "forward_dir": 1},
    "mtr_r_b": {"pwm": 18, "dir": 23, "enc_a": 25, "forward_dir": 1},
    "mtr_l_f": {"pwm": 13, "dir": 27, "enc_a": 20, "forward_dir": 0},
    "mtr_l_b": {"pwm": 12, "dir": 17, "enc_a": 16, "forward_dir": 0},
}
LEFT = ("mtr_l_f", "mtr_l_b")
RIGHT = ("mtr_r_f", "mtr_r_b")
PWM_FREQ = 1000
COUNTS_PER_REV = 800
WHEEL_CIRC_M = math.pi * 0.100      # WHEEL_D = 100 in chassis_v3.scad
IN = 0.0254

if len(sys.argv) < 2:
    sys.exit(__doc__)
FRONT_M = float(sys.argv[1]) * IN
GAP_M = (float(sys.argv[2]) if len(sys.argv) > 2 else 2.0) * IN
DUTY = float(sys.argv[3]) if len(sys.argv) > 3 else 0.25
if not 0 < DUTY <= 0.4:
    sys.exit("duty must be in (0, 0.4] for this test")
# Empirical end trim, Dec 3 2026: with the capture-time correction (23 mm) the robot still
# stopped 1 in short of a 2 in target (old code: 1.4 and 1.75 in short). The leftover is
# frame age before capture_array returns (~1 frame + ISP) plus blind-leg encoder
# over-travel on carpet; one constant covers both. Re-tune if speed, floor or wheels change.
STOP_TRIM_M = 0.025
STOP_AT_M = GAP_M + FRONT_M + STOP_TRIM_M   # lens-plane-to-bottle distance to stop at

THRESH = 0.4
CONFIRM = 3
HANDOFF_M = 0.45     # stereo range at which vision hands over to the encoders
KP = 0.001           # per-wheel balance: duty per count ahead of its reference
TRIM_MAX = 0.08
KT = 0.004           # steering: duty split per degree of bearing
TURN_MAX = 0.08
COAST_M = 0.008      # travel after power-off at ~0.25 duty (estimate; printed each run)
LOST_S = 1.0
MAX_TOTAL_M = 3.5
MAX_S = 30
WATCHDOG_S = 0.5

if STOP_AT_M >= HANDOFF_M:
    sys.exit(f"stop distance {STOP_AT_M:.2f} m from the lenses is beyond the hand-off "
             f"range {HANDOFF_M} m - check FRONT_IN / GAP_IN")

# --- motors and encoders -------------------------------------------------------------
counts, pwm_by, devices = {}, {}, []
for name, p in MOTORS.items():
    d = DigitalOutputDevice(p["dir"], initial_value=bool(p["forward_dir"]))
    pwm = PWMOutputDevice(p["pwm"], frequency=PWM_FREQ, initial_value=0)
    enc = DigitalInputDevice(p["enc_a"])
    counts[name] = 0

    def tick(n=name):
        counts[n] += 1
    enc.when_activated = tick
    pwm_by[name] = pwm
    devices += [pwm, d, enc]

lock = threading.Lock()
st = {"phase": "IDLE", "done": False, "turn": 0.0, "t0": None, "last_report": time.time(),
      "streak": 0, "last_seen": None, "ranges": [], "blind_base": None, "blind_target": 0.0,
      "handoff_range": None, "log_t": 0.0}
history = collections.deque(maxlen=250)   # (time, mean travel m), 50 Hz from drive()


def travel_at(t):
    """Mean wheel travel at time t, from the drive-loop history (nearest sample)."""
    h = list(history)
    if not h:
        return mean_travel()
    i = bisect.bisect_left([x[0] for x in h], t)
    i = min(i, len(h) - 1)
    return h[i][1]


def metres(c):
    return c / COUNTS_PER_REV * WHEEL_CIRC_M


def mean_travel(base=None):
    base = base or {n: 0 for n in counts}
    return metres(sum(counts[n] - base[n] for n in counts) / 4)


def all_off():
    for pwm in pwm_by.values():
        pwm.value = 0


def stop(why):
    with lock:
        all_off()
        if st["done"]:
            return
        st["done"] = True
        st["phase"] = "STOPPED"
        st["stop_counts"] = dict(counts)
    print(f"\nSTOP: {why}  (total travel {mean_travel():.3f} m)", flush=True)
    _thread.interrupt_main()


def drive():
    """50 Hz: base duty + steering split, minus per-wheel balance trim.
    TRACK: balance front vs rear within each side only (vision owns left vs right).
    SEARCH/BLIND: balance every wheel against the four-wheel mean (dead straight)."""
    while not st["done"]:
        phase = st["phase"]
        history.append((time.time(), mean_travel()))
        if phase in ("SEARCH", "TRACK", "BLIND"):
            base = st["blind_base"] if phase == "BLIND" else {n: 0 for n in counts}
            c = {n: counts[n] - base[n] for n in counts}
            if phase == "TRACK":
                ref = {n: sum(c[m] for m in side) / 2
                       for side in (LEFT, RIGHT) for n in side}
                turn = st["turn"]
            else:
                mean = sum(c.values()) / 4
                ref = {n: mean for n in c}
                turn = 0.0
            with lock:
                if not st["done"]:
                    for n in counts:
                        trim = max(-TRIM_MAX, min(TRIM_MAX, KP * (c[n] - ref[n])))
                        split = turn if n in LEFT else -turn   # + bearing: speed up left
                        pwm_by[n].value = max(0.0, min(1.0, DUTY + split - trim))
            if phase == "BLIND":
                if mean_travel(st["blind_base"]) >= st["blind_target"] - COAST_M:
                    stop(f"BLIND leg done ({st['blind_target']:.3f} m after hand-off at "
                         f"{st['handoff_range']:.3f} m)")
            if mean_travel() > MAX_TOTAL_M:
                stop(f"max travel {MAX_TOTAL_M} m")
            elif st["t0"] and time.time() - st["t0"] > MAX_S:
                stop(f"time limit {MAX_S} s")
        time.sleep(0.02)


def watchdog():
    while not st["done"]:
        if st["phase"] in ("SEARCH", "TRACK") and time.time() - st["last_report"] > WATCHDOG_S:
            stop("WATCHDOG: detection stalled")
        time.sleep(0.05)


# --- vision --------------------------------------------------------------------------
def best_bottle(dets):
    """(bearing_deg, range_m or None) of the most confident bottle, else None."""
    for lab, li, ri, d, x in sorted(stereo_range.match(dets), key=lambda p: -p[3]):
        if lab == "bottle":           # nearest matched bottle (largest disparity)
            return stereo_range.bearing(x), stereo_range.distance(d, d0)
    singles = [(s, (b[0] + b[2]) / 2) for side in (1, 0) for lab, s, b in dets[side]
               if lab == "bottle" and not stereo_range.clipped(b)]
    if singles:
        return stereo_range.bearing(max(singles)[1]), None
    return None


def report(dets):
    st["last_report"] = now = time.time()
    phase = st["phase"]
    if st["done"]:
        return
    if phase == "IDLE":
        st["phase"], st["t0"] = "SEARCH", now
        print(f"SEARCH: rolling at duty {DUTY}; target gap {GAP_M / IN:.1f} in "
              f"= {STOP_AT_M:.3f} m from the lenses", flush=True)
        return
    seen = best_bottle(dets)
    if phase == "SEARCH":
        st["streak"] = st["streak"] + 1 if seen else 0
        if st["streak"] >= CONFIRM:
            st["phase"], st["last_seen"] = "TRACK", now
            print(f"TRACK: bottle found at {mean_travel():.2f} m travelled", flush=True)
        return
    if phase != "TRACK":
        return
    if not seen:
        if now - st["last_seen"] > LOST_S:
            stop("bottle LOST while tracking")
        return
    st["last_seen"] = now
    bearing, rng = seen
    st["turn"] = max(-TURN_MAX, min(TURN_MAX, KT * bearing))
    if rng is not None:
        t_cap = (cam_detect.capture_t[0] + cam_detect.capture_t[1]) / 2
        st["ranges"] = (st["ranges"] + [(rng, travel_at(t_cap))])[-3:]
    if now - st["log_t"] > 0.3:
        st["log_t"] = now
        rtxt = f"{rng:.2f} m" if rng is not None else "  -   "
        print(f"  bearing {bearing:+5.1f} deg  range {rtxt}  turn {st['turn']:+.3f}",
              flush=True)
    if len(st["ranges"]) == 3:
        now_travel = mean_travel()
        fresh = [r - (now_travel - tr) for r, tr in st["ranges"]]   # range as of now
        r = statistics.median(fresh)
        if r > HANDOFF_M:
            return
        lag = statistics.median([x[0] for x in st["ranges"]]) - r
        with lock:
            st["blind_base"] = dict(counts)
            st["blind_target"] = max(0.0, r - STOP_AT_M)
            st["handoff_range"] = r
            st["turn"] = 0.0
            st["phase"] = "BLIND"
        print(f"BLIND: hand-off at {r:.3f} m (motion since capture: {lag * 1000:.0f} mm), "
              f"driving {st['blind_target']:.3f} m more on encoders", flush=True)


d0 = stereo_range.load_cal()
if d0 is None:
    sys.exit("no stereo calibration - run stereo_range.py --fit first")
def on_sigint(signum, frame):
    """External stop: motors off and mark done BEFORE detection shuts down, so the
    watchdog never mistakes the shutdown for a stall. No lock here (the main thread
    could be holding it); setting flags and zeroing duty is safe without it."""
    all_off()
    if not st["done"]:
        st["done"] = True
        st["phase"] = "STOPPED"
        st["stop_counts"] = dict(counts)
        print(f"\nSTOP: external (Ctrl-C / voice)  (total travel {mean_travel():.3f} m)",
              flush=True)
    raise KeyboardInterrupt


signal.signal(signal.SIGINT, on_sigint)
threading.Thread(target=drive, daemon=True).start()
threading.Thread(target=watchdog, daemon=True).start()
print(f"Starting cameras + Hailo (F_PX={stereo_range.F_PX:.0f}, D0={d0:.1f}); the robot "
      f"moves as soon as detection runs.")
try:
    cam_detect.run(thresh=THRESH, report=report, period=0)
finally:
    # Mark done FIRST so the drive/watchdog threads go quiet. Otherwise an external stop
    # (Ctrl-C, or "stop" from voice_bottle.py) shuts detection down, the watchdog sees it
    # stall, calls stop() -> interrupt_main(), and that second KeyboardInterrupt lands in
    # the coast sleep below and skips closing the devices (seen Dec 3 2026).
    with lock:
        all_off()
        if not st["done"]:
            st["done"] = True
            st["stop_counts"] = dict(counts)
            print(f"\nSTOP: external (Ctrl-C / voice)  (total travel {mean_travel():.3f} m)",
                  flush=True)
    try:
        time.sleep(0.5)                   # let it coast, then measure the coast
    except KeyboardInterrupt:
        pass
    sc = st.get("stop_counts")
    if sc:
        coast = metres(sum(counts[n] - sc[n] for n in counts) / 4)
        print(f"Coast after power-off: {coast * 1000:.0f} mm (COAST_M = {COAST_M * 1000:.0f})")
    for dev in devices:
        dev.close()
    print(f"Motors off. Encoders: {counts}", flush=True)
    print("Now measure: robot front to bottle front, inches. Target was "
          f"{GAP_M / IN:.1f} in.", flush=True)
