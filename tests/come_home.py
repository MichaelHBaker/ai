#!/usr/bin/env python3
"""Play-mode motion: "come" drives to the player's feet, "home" drives back to the start.

DRIVES ALL FOUR MOTORS. Started by head_voice.py as a CHILD process (never by hand while
the robot-voice service runs): the parent owns the cameras, so it feeds the target on
stdin, ~10 lines/s:
    P <bearing_deg> <feet_in>     player's legs: bearing (+ = robot right) and lens-to-feet
                                  distance in inches from the feet row (head_gate.feet_in)
    N                             no player in view
The parent sends SIGINT for "stop" and pulls PWM pins 12/13/18/19 down after this exits
(gpiozero leaves them floating), the same pattern as voice_bottle.py.

    come  SPIN in place toward the legs if they are more than SPIN_START_DEG off centre,
          else roll forward steering toward them; stop when the feet are STOP_LENS_IN from
          the lenses (GAP_IN from the robot's front). Stops on: arrived, player lost
          LOST_S, parent silent STALE_S, MAX_M travel, MAX_S time, SIGINT.
    home  replay every recorded wheel movement since the last home, backwards and in
          reverse order, then forget it. Retracing needs no turn calibration (no track
          width), but wheel slip on carpet makes it approximate.

PATH: every move appends signed per-side wheel travel to PATH_FILE (~/.robot_path.json,
Pi only); "home" consumes it. Encoders have one channel (no direction): the sign comes
from the direction each side was driven.
Camera 0 = robot RIGHT; bearing + = robot right. Left motors forward_dir=0 (mirror in
software).
"""
import json
import math
import os
import signal
import sys
import threading
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice, PWMOutputDevice

MOTORS = {   # BCM, per the MASTER PIN TABLE in chassis_v3.scad (same as approach_bottle)
    "mtr_r_f": {"pwm": 19, "dir": 24, "enc_a": 5,  "forward_dir": 1},
    "mtr_r_b": {"pwm": 18, "dir": 23, "enc_a": 25, "forward_dir": 1},
    "mtr_l_f": {"pwm": 13, "dir": 27, "enc_a": 20, "forward_dir": 0},
    "mtr_l_b": {"pwm": 12, "dir": 17, "enc_a": 16, "forward_dir": 0},
}
SIDES = {"L": ("mtr_l_f", "mtr_l_b"), "R": ("mtr_r_f", "mtr_r_b")}
PWM_FREQ = 1000
COUNTS_PER_REV = 800
WHEEL_CIRC_M = math.pi * 0.100
IN = 0.0254
PATH_FILE = os.path.expanduser("~/.robot_path.json")

FRONT_IN = 2.0           # robot front-most point is 2 in ahead of the lens plane
GAP_IN = 12.0            # owner, Dec 11 2026: "within a foot of me"
STOP_TRIM_IN = 1.0       # cut power this much early (coast + frame lag); tune on the floor
STOP_LENS_IN = GAP_IN + FRONT_IN + STOP_TRIM_IN
HANDOFF_IN = 24.0        # feet leave the frame bottom at ~17 in from the lenses (fit Dec 11):
                         # at this reading, drive the rest straight on the encoders
DUTY = 0.25              # same base duty as the bottle run
KT, TURN_MAX = 0.004, 0.08
SPIN_DUTY = 0.28
SPIN_START_DEG, SPIN_END_DEG = 25.0, 10.0
HOME_DUTY, MIN_DUTY = 0.28, 0.16
KP, TRIM_MAX = 0.001, 0.06     # front/rear balance within a side
SEG_M = 0.05
LOST_S = 1.0
STALE_S = 0.6
MAX_M = 4.0
MAX_S = 40
SEG_TIMEOUT_S = 4.0

# --- motors ----------------------------------------------------------------------------
counts, pwm_by, dir_by, devices = {}, {}, {}, []
for name, p in MOTORS.items():
    d = DigitalOutputDevice(p["dir"], initial_value=bool(p["forward_dir"]))
    pwm = PWMOutputDevice(p["pwm"], frequency=PWM_FREQ, initial_value=0)
    enc = DigitalInputDevice(p["enc_a"])
    counts[name] = 0

    def tick(n=name):
        counts[n] += 1
    enc.when_activated = tick
    pwm_by[name], dir_by[name] = pwm, d
    devices += [pwm, d, enc]

sign = {"L": 1, "R": 1}                  # direction each side is being driven
travel = {"L": 0.0, "R": 0.0}            # signed metres since start (both wheels' mean)
last_counts = dict(counts)
seg = {"L": 0.0, "R": 0.0}
path = []                                # [[dL, dR], ...] recorded this run
total = {"m": 0.0}
done = {"flag": False}


def metres(c):
    return c / COUNTS_PER_REV * WHEEL_CIRC_M


def all_off():
    for pwm in pwm_by.values():
        pwm.value = 0


def set_side(side, duty):
    """Signed duty: + forward, - backward. Balances front vs rear within the side."""
    if duty == 0:                        # stop: keep the direction (no settle pause -
        for n in SIDES[side]:            # Dec 11 sim: that pause let the other side run
            pwm_by[n].value = 0          # alone at every segment end and bent the path)
        return
    s = 1 if duty > 0 else -1
    if s != sign[side]:
        for n in SIDES[side]:
            pwm_by[n].value = 0
        time.sleep(0.03)                 # let the wheel settle before reversing
        sign[side] = s
    f, b = SIDES[side]
    diff = counts[f] - counts[b]
    for n in SIDES[side]:
        dir_by[n].value = bool(MOTORS[n]["forward_dir"]) if s > 0 else \
            not bool(MOTORS[n]["forward_dir"])
        trim = max(-TRIM_MAX, min(TRIM_MAX, KP * (diff if n == f else -diff)))
        pwm_by[n].value = 0.0 if duty == 0 else max(0.0, min(0.6, abs(duty) - trim))


def odometry():
    """Accumulate signed per-side travel and the path segments."""
    for side, names in SIDES.items():
        dc = sum(counts[n] - last_counts[n] for n in names) / 2
        dm = sign[side] * metres(dc)
        travel[side] += dm
        seg[side] += dm
        total["m"] += abs(dm) / 2
    last_counts.update(counts)
    if abs(seg["L"]) + abs(seg["R"]) >= SEG_M:
        flush_seg()


def flush_seg():
    if seg["L"] or seg["R"]:
        path.append([round(seg["L"], 4), round(seg["R"], 4)])
        seg["L"] = seg["R"] = 0.0


def load_path():
    try:
        with open(PATH_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_path(p):
    with open(PATH_FILE, "w") as f:
        json.dump(p, f)


# --- target from the parent --------------------------------------------------------------
target = {"t": 0.0, "seen": 0.0, "bearing": None, "feet": None}


def reader():
    for line in sys.stdin:
        parts = line.split()
        now = time.time()
        target["t"] = now
        if parts and parts[0] == "P" and len(parts) == 3:
            target.update(seen=now, bearing=float(parts[1]), feet=float(parts[2]))


def finish(why):
    all_off()
    done["flag"] = True
    print(f"RESULT {why}", flush=True)


def come():
    threading.Thread(target=reader, daemon=True).start()
    t0, mode, last_log = time.time(), "start", 0.0
    blind_to = None                      # forward travel (m) at which to stop, once blind
    while True:
        now = time.time()
        odometry()
        fwd = (travel["L"] + travel["R"]) / 2
        if blind_to is not None:
            if fwd >= blind_to:
                return finish(f"arrived blind (hand-off at {handoff:.0f} in)")
            if total["m"] > MAX_M or now - t0 > MAX_S:
                return finish("max_travel" if total["m"] > MAX_M else "time")
            set_side("L", DUTY)
            set_side("R", DUTY)
            time.sleep(0.02)
            continue
        if target["t"] and now - target["t"] > STALE_S:
            return finish("stale")
        if mode != "start" and now - target["seen"] > LOST_S:
            return finish("lost")
        if total["m"] > MAX_M:
            return finish("max_travel")
        if now - t0 > MAX_S:
            return finish("time")
        if target["bearing"] is None:
            if now - t0 > 2.0:
                return finish("lost")
            time.sleep(0.05)
            continue
        b, feet = target["bearing"], target["feet"]
        if feet <= STOP_LENS_IN:
            return finish(f"arrived feet {feet:.0f} in")
        if feet <= HANDOFF_IN and mode == "track" and abs(b) < SPIN_END_DEG:
            handoff = feet
            blind_to = fwd + (feet - STOP_LENS_IN) * IN
            print(f"  BLIND: feet {feet:.1f} in, {feet - STOP_LENS_IN:.1f} in more on "
                  f"the encoders", flush=True)
            continue
        if mode in ("start", "track") and abs(b) > SPIN_START_DEG:
            mode = "spin"
        elif mode in ("start", "spin") and abs(b) < SPIN_END_DEG:
            mode = "track"
        elif mode == "start":
            mode = "track"
        if mode == "spin":
            s = 1 if b > 0 else -1               # + bearing (right): left fwd, right back
            set_side("L", s * SPIN_DUTY)
            set_side("R", -s * SPIN_DUTY)
        else:
            turn = max(-TURN_MAX, min(TURN_MAX, KT * b))
            set_side("L", DUTY + turn)
            set_side("R", DUTY - turn)
        if now - last_log > 0.5:
            last_log = now
            print(f"  {mode:5s} bearing {b:+5.1f}  feet {feet:5.1f} in  "
                  f"travel {total['m']:.2f} m", flush=True)
        time.sleep(0.02)


def home():
    p = load_path()
    if not p:
        return finish("no_path")
    back = [[-dl, -dr] for dl, dr in reversed(p)]
    print(f"  replaying {len(back)} segments backwards", flush=True)
    goal = {"L": 0.0, "R": 0.0}
    t0 = time.time()
    for i, (dl, dr) in enumerate(back):
        goal["L"] += dl
        goal["R"] += dr
        big = max(abs(dl), abs(dr)) or 1
        ts = time.time()
        while True:
            odometry()
            left = {s: goal[s] - travel[s] for s in "LR"}
            for s, d in (("L", dl), ("R", dr)):
                if abs(left[s]) < 0.004 or (left[s] > 0) != (d > 0) or abs(d) < 0.001:
                    set_side(s, 0)
                else:
                    duty = max(MIN_DUTY, HOME_DUTY * abs(d) / big)
                    set_side(s, duty if d > 0 else -duty)
            if all(pwm_by[n].value == 0 for n in pwm_by):
                break
            if time.time() - ts > SEG_TIMEOUT_S or time.time() - t0 > MAX_S * 2:
                return finish("home_timeout")    # finally saves path-so-far + this run
            time.sleep(0.02)
    all_off()
    try:
        os.remove(PATH_FILE)
    except OSError:
        pass
    path.clear()                         # nothing new to record: we are home
    return finish("home")


def on_sigint(signum, frame):
    all_off()
    raise KeyboardInterrupt


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    if kind not in ("come", "home"):
        sys.exit("usage: come_home.py come|home   (child of head_voice.py)")
    signal.signal(signal.SIGINT, on_sigint)
    signal.signal(signal.SIGTERM, on_sigint)
    try:
        come() if kind == "come" else home()
    except KeyboardInterrupt:
        print("RESULT stopped", flush=True)
    finally:
        all_off()
        time.sleep(0.3)                  # coast, then count it as travel too
        odometry()
        flush_seg()
        if kind == "come" or (kind == "home" and path):
            save_path(load_path() + path)
        for dev in devices:
            dev.close()
        print(f"  total travel {total['m']:.2f} m; path saved {len(path)} segments",
              flush=True)


if __name__ == "__main__":
    main()
