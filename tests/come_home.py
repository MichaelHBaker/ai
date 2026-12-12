#!/usr/bin/env python3
"""Play-mode motion: "come" drives to the player's feet, "home" drives back to the start,
"chase" plays catch (kids' game: approach the legs, wait for them to move, go again).

DRIVES ALL FOUR MOTORS. Started by head_voice.py as a CHILD process (never by hand while
the robot-voice service runs): the parent owns the cameras, so it feeds the target on
stdin, ~10 lines/s:
    P <bearing_deg> <feet_in> [t] player's legs (t: time.time() the picture was taken): bearing (+ = robot right) and lens-to-feet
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
HOME_DUTY = 0.22         # backing up blind: slower than "come"
KS = 2.5                 # duty per metre of left/right travel difference (~KP per count)
KP, TRIM_MAX = 0.001, 0.06     # front/rear balance within a side
SEG_M = 0.05
LOST_S = 1.0
STALE_S = 0.6
MAX_M = 4.0
MAX_S = 40
# chase (kids' catch game, owner Dec 11 2026): approach the legs, wait until they move,
# go again - faster when they are far away.
CHASE_MIN, CHASE_MAX = 0.22, 0.40    # duty near / far. MAX is a first guess: raise it
CHASE_K = 0.006          # duty per inch beyond the stop distance   only after a floor test
RAMP = 0.8               # duty per second: no jerks
MOVED_IN = 8.0           # caught -> chase again once the feet are this much farther away
CAUGHT_PAUSE_S = 3.0     # head start after "got you"
GO_MAX_M, GO_MAX_S = 3.0, 15     # one chase longer than this: give up, wait ("too fast")
GAME_MAX_M = 60.0
FRESH_S = 0.5            # only a picture this new moves the robot
DEG_PER_M = 320.0        # spin: degrees of robot turn per metre of wheel travel (first
                         # guess; learned from every turn pulse, logged as "deg/m")
PULSE_FRAC = 0.8         # turn this fraction of the bearing per pulse (no overshoot)
SETTLE_S = 0.15          # after a pulse: only pictures taken this long after the stop
LOOK_S = 0.8             # no legs this long after a pulse: not in view
EDGE_DEG = 22.0          # lost at more than this off centre = left the view at the side
SEARCH_DEG = 35.0        # search pulse size ...
SEARCH_MAX = 10          # ... at most this many (~a full turn)
# OBSTACLES (Dec 11 2026: it ran into things chasing the legs). The parent sends every
# non-person object the Hailo finds (chair, couch, table, toys ...) with its floor distance
# (bottom row of its box, same fit as the feet) and its left/right edge bearings.
HALF_W_IN = 9.0          # half the robot's width + margin: the corridor it drives through
LOOK_AHEAD_IN = 36.0     # objects farther than this do not stop it (yet)
OBST_FRESH_S = 0.6
# STALL: driven forward but the wheels hardly turn = pushing against something.
STALL_S, STALL_M = 0.5, 0.03     # less than STALL_M of wheel travel in STALL_S at drive duty
BACK_M = 0.08            # then back off this much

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
obstacles = {"t": 0.0, "list": []}      # [(dist_in, left_deg, right_deg)]


def reader():
    for line in sys.stdin:
        parts = line.split()
        now = time.time()
        target["t"] = now
        if parts and parts[0] == "O" and len(parts) >= 2:
            v = [float(x) for x in parts[2:]]
            obstacles.update(t=float(parts[1]),
                             list=[tuple(v[i:i + 3]) for i in range(0, len(v) - 2, 3)])
            continue
        if parts and parts[0] == "P" and len(parts) in (3, 4):
            # 4th field: when the picture was taken (same clock) - the parent repeats the
            # last detection at 10 Hz, so arrival time is not picture time
            target.update(seen=float(parts[3]) if len(parts) == 4 else now,
                          bearing=float(parts[1]), feet=float(parts[2]))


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


def blocked(b, feet):
    """An object in the corridor toward bearing b, nearer than the player and LOOK_AHEAD_IN:
    -> (label-free) description, else None."""
    if time.time() - obstacles["t"] > OBST_FRESH_S:
        return None
    reach = LOOK_AHEAD_IN if feet in (0.0, 999.0) else min(LOOK_AHEAD_IN, feet - 4)
    for d, a0, a1 in obstacles["list"]:
        if d >= 999:                     # bottom above the horizon: not on the floor
            continue
        d = d or 12.0                    # bottom below the frame: very close
        if d >= reach:
            continue
        x0 = d * math.sin(math.radians(a0 - b))
        x1 = d * math.sin(math.radians(a1 - b))
        if x0 < HALF_W_IN and x1 > -HALF_W_IN:
            return f"{d:.0f} in at {a0:+.0f}..{a1:+.0f} deg"
    return None


def chase():
    """Kids' catch game: wait -> (legs moved away or sideways) go -> caught -> wait ...
    Prints EVENT caught / EVENT tired for the parent to speak. Never exits on its own
    except for safety (parent silent, GAME_MAX_M); the parent stops it with SIGINT.

    TURNING is pulse-and-look (Dec 11 2026 floor test: a continuous spin ran ~100 deg/s on
    camera views up to 2 s old, overshot, and lost the player): spin an encoder-measured
    amount (deg_per_m, learned from each pulse), stop, wait for a picture taken AFTER the
    stop, decide again. Legs lost near the edge of the view -> SEARCH: pulses toward the
    side they left by. Only FRESH pictures (FRESH_S) move the robot."""
    threading.Thread(target=reader, daemon=True).start()
    st = {"state": "wait", "paused_until": 0.0, "go": None, "blind_to": 0.0,
          "pulse": None, "look_after": 0.0, "search_n": 0, "searched": True}
    cur, last_log, last_t = 0.0, 0.0, time.time()
    rate = {"deg_per_m": DEG_PER_M}
    last_b = {"b": 0.0, "prev": 0.0, "t": 0.0}    # last FRESH bearings: which way they went

    def fwd():
        return (travel["L"] + travel["R"]) / 2

    stall = {"since": None, "base": 0.0}

    def wheel():
        return (abs(travel["L"]) + abs(travel["R"])) / 2

    def stalled(now):
        """Call while driving forward at drive duty; True if pushing against something."""
        if stall["since"] is None:
            stall.update(since=now, base=wheel())
            return False
        if now - stall["since"] >= STALL_S:
            moved = wheel() - stall["base"]
            stall.update(since=now, base=wheel())
            return moved < STALL_M
        return False

    def back_off():
        base = (travel["L"] + travel["R"]) / 2
        t0 = time.time()
        while (travel["L"] + travel["R"]) / 2 > base - BACK_M and time.time() - t0 < 1.5:
            set_side("L", -CHASE_MIN)
            set_side("R", -CHASE_MIN)
            time.sleep(0.02)
            odometry()
        all_off()

    def caught(kind):
        all_off()
        stall["since"] = None
        st.update(state="wait", paused_until=time.time() + CAUGHT_PAUSE_S)
        moved = fwd() - st["go"][2] if st["go"] else 0.0
        if kind != "caught" or moved > 0.15:      # no "got you" for a turn on the spot
            print(f"EVENT {kind}", flush=True)
        print(f"  {kind.upper()} after {moved:.2f} m forward", flush=True)

    def start_pulse(deg, why):
        """Spin toward + (right) or - (left) by about deg, then look."""
        goal = max(0.02, PULSE_FRAC * abs(deg) / rate["deg_per_m"])
        st.update(state="turn", pulse=(1 if deg > 0 else -1, goal, dict(travel), deg))
        print(f"  {why}: pulse {deg:+.0f} deg ({goal * 100:.0f} cm of wheel)", flush=True)

    def go_now(why):
        st["go"] = (time.time(), total["m"], fwd())
        print(f"  GO ({why}): bearing {target['bearing']:+.1f}  "
              f"feet {target['feet']:.0f} in", flush=True)

    def decide(b, feet):
        """After a look (fresh picture, robot still): turn more, track, or caught."""
        if abs(b) > SPIN_END_DEG:
            start_pulse(b, "turn")
        elif feet <= STOP_LENS_IN:
            caught("caught")
        else:
            st["state"] = "track"

    def lost_side():
        """Legs gone: if they were near the edge of the view, search toward that side;
        else wait where we are (they may come back in front)."""
        st["searched"] = True
        # where they were heading: close up a running kid crosses the view between two
        # pictures (sim, Dec 11 2026), so extrapolate one picture ahead
        ahead = last_b["b"] + (last_b["b"] - last_b["prev"])
        if abs(ahead) > EDGE_DEG:
            last_b["b"] = ahead
            st["go"] = (time.time(), total["m"], fwd())      # search gets its own time
            st["search_n"] = 1
            print(f"  lost them at {last_b['b']:+.0f} deg - searching that way", flush=True)
            start_pulse(SEARCH_DEG * (1 if last_b["b"] > 0 else -1), "search")
        else:
            st["state"] = "wait"
            print("  lost the legs - waiting", flush=True)

    while True:
        now = time.time()
        dt, last_t = now - last_t, now
        odometry()
        if len(path) > 2000:
            path.clear()                 # chase is never replayed by "home"
        if target["t"] and now - target["t"] > STALE_S:
            return finish("stale")
        if total["m"] > GAME_MAX_M:
            return finish("max_travel")
        b, feet = target["bearing"], target["feet"]
        age = now - target["seen"] if b is not None else 99.0
        fresh = age <= FRESH_S
        if fresh and target["seen"] != last_b["t"]:      # a new picture
            last_b.update(prev=last_b["b"], b=b, t=target["seen"])
            st["searched"] = False
        state = st["state"]
        if state in ("track", "turn", "look", "blind") and st["go"] and (
                now - st["go"][0] > GO_MAX_S or total["m"] - st["go"][1] > GO_MAX_M):
            caught("tired")
            continue

        if state in ("track", "blind") and b is not None:
            why = blocked(b, feet)
            if why:
                print(f"  BLOCKED: object {why}", flush=True)
                caught("blocked")
                continue
        if state in ("track", "blind") and cur_driving(st, cur) and stalled(now):
            print("  STUCK: wheels driven but hardly turning - backing off", flush=True)
            all_off()
            back_off()
            caught("stuck")
            continue
        if not (state in ("track", "blind") and cur_driving(st, cur)):
            stall["since"] = None        # holding still / turning: not a stall
        if state == "blind":
            if fwd() >= st["blind_to"]:
                caught("caught")
            else:
                set_side("L", CHASE_MIN)
                set_side("R", CHASE_MIN)
        elif state == "turn":
            s, goal, base, deg = st["pulse"]
            done = (abs(travel["L"] - base["L"]) + abs(travel["R"] - base["R"])) / 2
            if done >= goal:
                all_off()
                st.update(state="look", look_after=now + SETTLE_S,
                          pulse=(s, goal, base, deg, done))
            else:
                set_side("L", s * SPIN_DUTY)
                set_side("R", -s * SPIN_DUTY)
        elif state == "look":
            all_off()
            s, goal, base, deg, done = st["pulse"]
            if b is not None and target["seen"] > st["look_after"]:     # picture after stop
                if not st["search_n"] and done > 0.02 and abs(deg) > 15:
                    turned = deg - b                  # how far the view actually moved
                    if 0.3 < turned / deg < 2.0:
                        est = abs(turned) / done
                        rate["deg_per_m"] = max(120, min(700, 0.5 * rate["deg_per_m"]
                                                         + 0.5 * est))
                        print(f"  turned {turned:+.0f} deg in {done * 100:.0f} cm -> "
                              f"{rate['deg_per_m']:.0f} deg/m", flush=True)
                if st["search_n"]:
                    print(f"  FOUND after {st['search_n']} search pulses", flush=True)
                    st["search_n"] = 0
                    go_now("found")
                decide(b, feet)
            elif now - st["look_after"] > LOOK_S:      # nothing in view after the pulse
                if st["search_n"] >= SEARCH_MAX:
                    print("  search gave up - waiting", flush=True)
                    st.update(state="wait", search_n=0, searched=True)
                else:
                    st["search_n"] += 1
                    start_pulse(SEARCH_DEG * (1 if last_b["b"] > 0 else -1), "search")
        elif state == "track":
            if age > LOST_S:
                all_off()
                cur = 0.0
                lost_side()
            elif not fresh:
                all_off()                        # old picture: hold still, wait for a new one
                cur = 0.0
            elif feet <= STOP_LENS_IN:           # 0 = feet below the frame: very close
                caught("caught")
            elif abs(b) > SPIN_START_DEG:
                all_off()
                cur = 0.0
                start_pulse(b, "turn")
            elif feet <= HANDOFF_IN and abs(b) < SPIN_END_DEG:
                st.update(state="blind", blind_to=fwd() + (feet - STOP_LENS_IN) * IN)
            else:
                want = max(CHASE_MIN, min(CHASE_MAX, CHASE_MIN + CHASE_K
                                          * (min(feet, 120) - STOP_LENS_IN)))
                cur = max(CHASE_MIN, min(want, cur + RAMP * dt)) if want > cur else want
                turn = max(-TURN_MAX, min(TURN_MAX, KT * b))
                set_side("L", cur + turn)
                set_side("R", cur - turn)
        else:                                    # wait
            all_off()
            cur = 0.0
            if now < st["paused_until"]:
                pass
            elif fresh and (feet >= STOP_LENS_IN + MOVED_IN or abs(b) > SPIN_START_DEG) \
                    and (abs(b) > SPIN_START_DEG or not blocked(b, feet)):
                go_now("moved")
                if abs(b) > SPIN_START_DEG:
                    start_pulse(b, "turn")
                else:
                    st["state"] = "track"
            elif age > LOST_S and not st["searched"]:
                lost_side()
            if st["state"] == "wait" and now - last_log > 2.0:
                # Dec 12 2026: "let's play" -> 22 s of waiting with nothing in the log
                last_log = now
                why = ("no fresh picture of legs" if not fresh else
                       f"too close ({feet:.0f} in, goes at {STOP_LENS_IN + MOVED_IN:.0f})"
                       if feet < STOP_LENS_IN + MOVED_IN and abs(b) <= SPIN_START_DEG else
                       f"blocked: object {blocked(b, feet)}" if blocked(b, feet) else
                       "pausing after a catch")
                print(f"  waiting: {why}  (bearing {b if b is not None else 0:+.0f})",
                      flush=True)
                if why.startswith("blocked"):
                    print("EVENT blocked", flush=True)   # parent: "oops! something is in
                                                         # my way", at most every 15 s
        if now - last_log > 0.5 and st["state"] in ("track", "blind"):
            last_log = now
            print(f"  {st['state']} bearing {b:+5.1f}  feet {feet:5.1f} in  age {age:.2f} s  "
                  f"duty {cur:.2f}  travel {total['m']:.2f} m", flush=True)
        time.sleep(0.02)



def cur_driving(st, cur):
    """Forward drive is on: blind runs at CHASE_MIN, track at cur (0 while holding still)."""
    return st["state"] == "blind" or cur >= CHASE_MIN


def primitives(p):
    """Path segments -> [kind, metres]: "line" (sides same direction; + = forward, mean of
    the two sides) or "spin" (sides opposite; + = turned right, mean wheel travel).
    Consecutive same-kind segments are SUMMED, so steering wiggles vanish and an
    interrupted home (recorded as backward lines) cancels the forward lines before it."""
    out = []                                     # [kind, metres, sum dl, sum dr]
    for dl, dr in p:
        kind, amt = ("spin", (dl - dr) / 2) if dl * dr < 0 else ("line", (dl + dr) / 2)
        if out and out[-1][0] == kind:
            out[-1][1] += amt
            out[-1][2] += dl
            out[-1][3] += dr
        else:
            out.append([kind, amt, dl, dr])
    return [o for o in out if abs(o[1]) > 0.01]


def move(kind, amt, ratio, deadline):
    """Drive one primitive with both sides running together, left travel kept at `ratio` x
    right travel - the ratio the robot had on the way out. Dec 11 2026: the right encoders
    count ~4% more than the left when the robot goes dead straight (camera-steered), so
    forcing EQUAL counts curves it; and the old segment-by-segment replay stopped one side
    at every 5 cm and turned sharply into a chair."""
    base = dict(travel)
    hold = None                          # bearing to keep the player at, while backing up
    s = 1 if amt > 0 else -1
    dl_sign, dr_sign = (s, s) if kind == "line" else (s, -s)
    duty = HOME_DUTY if kind == "line" else SPIN_DUTY
    while True:
        odometry()
        pl, pr = abs(travel["L"] - base["L"]), abs(travel["R"] - base["R"])
        if (pl + pr) / 2 >= abs(amt) - 0.01:
            break
        if time.time() > deadline:
            return False
        seen = time.time() - target["seen"] < 0.5 and target["bearing"] is not None
        if kind == "line" and s < 0 and seen:
            # Backing away from the player: steer to keep them at the bearing they had
            # when home started (Dec 11 2026: holding the outbound L/R ratio 0.947 curved
            # it right - wheels slip differently going backwards). + error -> turn right
            # -> left side LESS backward.
            if hold is None:
                hold = target["bearing"]
                print(f"  backing up holding the player at {hold:+.1f} deg", flush=True)
            turn = max(-TURN_MAX, min(TURN_MAX, KT * (target["bearing"] - hold)))
            set_side("L", -(duty - turn))
            set_side("R", -(duty + turn))
        else:
            if kind == "line" and s < 0:
                ratio = 1.0                  # no player in view: equal counts
            trim = max(-TRIM_MAX, min(TRIM_MAX, KS * (pl - ratio * pr)))   # L ahead -> slow L
            set_side("L", dl_sign * (duty - trim))
            set_side("R", dr_sign * (duty + trim))
        time.sleep(0.02)
    set_side("L", 0)
    set_side("R", 0)
    time.sleep(0.15)
    odometry()
    pl, pr = abs(travel["L"] - base["L"]), abs(travel["R"] - base["R"])
    print(f"  {kind} {amt:+.2f} m done: L/R travel {pl / max(pr, 1e-6):.3f}"
          + (" (steered by the player)" if hold is not None else ""), flush=True)
    return True


def home():
    threading.Thread(target=reader, daemon=True).start()
    prims = primitives(load_path())
    if not prims:
        return finish("no_path")
    back = [[k, -a, abs(dl) / max(abs(dr), 1e-6)] for k, a, dl, dr in reversed(prims)]
    print("  home: " + ", ".join(f"{k} {a:+.2f} m (L/R {r:.3f})" for k, a, r in back),
          flush=True)
    deadline = time.time() + MAX_S * 2
    for kind, amt, ratio in back:
        if not move(kind, amt, min(1.2, max(0.83, ratio)), deadline):
            return finish("home_timeout")    # finally saves path + this run (they cancel)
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
    if kind not in ("come", "home", "chase"):
        sys.exit("usage: come_home.py come|home|chase   (child of head_voice.py)")
    signal.signal(signal.SIGINT, on_sigint)
    signal.signal(signal.SIGTERM, on_sigint)
    try:
        {"come": come, "home": home, "chase": chase}[kind]()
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
