#!/usr/bin/env python3
"""Play-mode motion: "come" drives to the player's feet, "chase" plays catch (kids' game: approach the legs, wait for them to move, go again).

DRIVES ALL FOUR MOTORS. Started by head_voice.py as a CHILD process (never by hand while
the robot-voice service runs): the parent owns the cameras, so it feeds the target on
stdin, ~10 lines/s:
    P <bearing_deg> <feet_in> [t] player's legs (t: clock() the picture was taken): bearing (+ = robot right) and lens-to-feet
                                  distance in inches from the feet row (head_gate.feet_in)
    N                             no player in view
The parent sends SIGINT for "stop" and pulls PWM pins 12/13/18/19 down after this exits
(gpiozero leaves them floating), the same pattern as voice_bottle.py.

    come  SPIN in place toward the legs if they are more than SPIN_START_DEG off centre,
          else roll forward steering toward them; stop when the feet are STOP_LENS_IN from
          the lenses (GAP_IN from the robot's front). Stops on: arrived, player lost
          LOST_S, parent silent STALE_S, MAX_M travel, MAX_S time, SIGINT.
No "home" (owner, Dec 12 2026: "get rid of anything having to do with home"); the path
replay is in git history as come_home.py (up to 7d55234).
Encoders have one channel (no direction): the sign comes from the direction each side
was driven.
Camera 0 = robot RIGHT; bearing + = robot right. Left motors forward_dir=0 (mirror in
software).
"""
import math
import signal
import sys
import threading
import time


def clock():
    """Seconds for timers. Not time.time(): Dec 12 2026 the clock jumped 25 s when Wi-Fi
    synced it mid-chase and the chase stopped as 'stale'. Monotonic never jumps and is the
    same in every process (drive.py compares head_gate's picture times); + 1e9 keeps
    0.0 meaning 'long ago'."""
    return time.monotonic() + 1e9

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
KP, TRIM_MAX = 0.001, 0.06     # front/rear balance within a side
LOST_S = 1.0
STALE_S = 0.6
MAX_M = 4.0
MAX_S = 40
# chase (kids' catch game, owner Dec 11 2026): approach the legs, wait until they move,
# go again - faster when they are far away.
CHASE_MIN, CHASE_MAX = 0.22, 0.40    # duty near / far (MAX before any speed-up)
# Owner, Dec 12 2026: "speed up instead of saying you are too fast, and slow on approach".
SLOW_IN = 48.0           # nearer than this: slow down in a straight line to CHASE_MIN at
                         # HANDOFF_IN (was: still ~0.37 at 40 in)
BOOST_STEP, BOOST_MAX = 0.05, 0.15   # not closing in -> top speed +0.05, up to 0.55
                                     # (set_side caps at 0.6). Untested above 0.40.
BOOST_EVERY_S, CLOSING_IN = 2.0, 6.0   # check every 2 s of driving: closed < 6 in -> boost
RAMP = 0.8               # duty per second: no jerks
MOVED_IN = 8.0           # caught -> chase again once the feet are this much farther away
CAUGHT_PAUSE_S = 3.0     # head start after "got you"
GO_MAX_M, GO_MAX_S = 6.0, 30     # one chase longer than this: give up, wait ("too fast").
# Only after the speed-up is used up - a safety stop now, not the normal end.
# Counts FORWARD driving only (Dec 12 2026: turning and searching counted too - spin wheel
# travel and look pauses - and it said "you are too fast for me!" 5 times in 4 minutes).
GAME_MAX_M = 60.0
FRESH_S = 0.5            # only a picture this new moves the robot
DEG_PER_M = 320.0        # spin: degrees of robot turn per metre of wheel travel (first
                         # guess; learned from every turn pulse, logged as "deg/m")
PULSE_FRAC = 0.8         # turn this fraction of the bearing per pulse (no overshoot)
SETTLE_S = 0.15          # after a pulse: only pictures taken this long after the stop
LOOK_S = 0.8             # no legs this long after a pulse: not in view
SEARCH_LOOK_S = 1.5      # ... after a SEARCH pulse (legs at the edge score low at first)
EDGE_DEG = 22.0          # lost at more than this off centre = left the view at the side
SEARCH_DEG = 35.0        # search pulse size ...
SEARCH_MAX = 10          # ... at most this many (~a full turn)
# No camera obstacle detection: the Hailo objects + stereo floor check (Dec 11-12 2026)
# stopped it for things far away or not there at all; owner: "remove all the object
# detection logic and we can start again". It is in git history (up to 257ac5f).
# STALL: driven forward but the wheels hardly turn = pushing against something.
STALL_S, STALL_M = 0.5, 0.03     # less than STALL_M of wheel travel in STALL_S at drive duty
BACK_M = 0.08            # then back off this much
# STUCK TURNING (Dec 12 2026: wedged against something, it pulsed toward the player 11
# times in 11 s - wheels turning, view not moving). Encoders count a slipping wheel, so
# the CAMERA decides: a pulse that moved the view less than NO_TURN_FRAC of its size,
# NO_TURN_N times in a row = stuck. A pulse that cannot finish in PULSE_MAX_S = stuck too.
NO_TURN_FRAC, NO_TURN_N = 0.25, 3
PULSE_MAX_S = 2.0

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
    """Accumulate signed per-side travel."""
    for side, names in SIDES.items():
        dc = sum(counts[n] - last_counts[n] for n in names) / 2
        dm = sign[side] * metres(dc)
        travel[side] += dm
        total["m"] += abs(dm) / 2
    last_counts.update(counts)


# --- target from the parent --------------------------------------------------------------
target = {"t": 0.0, "seen": 0.0, "bearing": None, "feet": None}


def reader():
    for line in sys.stdin:
        parts = line.split()
        now = clock()
        target["t"] = now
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
    t0, mode, last_log = clock(), "start", 0.0
    blind_to = None                      # forward travel (m) at which to stop, once blind
    while True:
        now = clock()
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
          "pulse": None, "look_after": 0.0, "search_n": 0, "searched": True,
          "drive_s": 0.0}
    cur, last_log, last_t = 0.0, 0.0, clock()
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
        t0 = clock()
        while (travel["L"] + travel["R"]) / 2 > base - BACK_M and clock() - t0 < 1.5:
            set_side("L", -CHASE_MIN)
            set_side("R", -CHASE_MIN)
            time.sleep(0.02)
            odometry()
        all_off()

    def caught(kind):
        all_off()
        stall["since"] = None
        st.update(state="wait", paused_until=clock() + CAUGHT_PAUSE_S)
        moved = fwd() - st["go"][2] if st["go"] else 0.0
        if kind != "caught" or moved > 0.15:      # no "got you" for a turn on the spot
            print(f"EVENT {kind}", flush=True)
        print(f"  {kind.upper()} after {moved:.2f} m forward", flush=True)

    def start_pulse(deg, why):
        """Spin toward + (right) or - (left) by about deg, then look."""
        goal = max(0.02, PULSE_FRAC * abs(deg) / rate["deg_per_m"])
        st.update(state="turn", pulse=(1 if deg > 0 else -1, goal, dict(travel), deg),
                  turn_t=clock())
        print(f"  {why}: pulse {deg:+.0f} deg ({goal * 100:.0f} cm of wheel)", flush=True)

    def go_now(why):
        st["go"] = (clock(), total["m"], fwd())
        st["drive_s"] = 0.0
        st.update(boost=0.0, boost_t=0.0, boost_feet=None)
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
            st["go"] = (clock(), total["m"], fwd())      # search gets its own time
            st["drive_s"] = 0.0
            st["search_n"] = 1
            print(f"  lost them at {last_b['b']:+.0f} deg - searching that way", flush=True)
            start_pulse(SEARCH_DEG * (1 if last_b["b"] > 0 else -1), "search")
        else:
            st["state"] = "wait"
            print("  lost the legs - waiting", flush=True)

    while True:
        now = clock()
        dt, last_t = now - last_t, now
        odometry()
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
        if state in ("track", "blind"):
            st["drive_s"] += dt
        if state in ("track", "blind") and st["go"] and (
                st["drive_s"] > GO_MAX_S or fwd() - st["go"][2] > GO_MAX_M):
            caught("tired")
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
            if now - st["turn_t"] > PULSE_MAX_S:
                print("  STUCK: turn pulse did not finish - backing off", flush=True)
                all_off()
                back_off()
                st["no_turn"] = 0
                caught("stuck")
                continue
            # Dec 12 2026: "there you are!" (legs seen mid-turn) and it searched 7 more
            # pulses - a search pulse now STOPS as soon as legs show up, then looks
            seen_now = st["search_n"] and b is not None and target["seen"] > st["turn_t"]
            if done >= goal or seen_now:
                all_off()
                if seen_now:
                    print(f"  search: legs seen at {b:+.0f} deg - stopping to look",
                          flush=True)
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
                    st["no_turn"] = (st.get("no_turn", 0) + 1
                                     if abs(turned) < NO_TURN_FRAC * abs(deg) else 0)
                    if st["no_turn"] >= NO_TURN_N:
                        print(f"  STUCK: {NO_TURN_N} turn pulses, view hardly moved - "
                              "backing off", flush=True)
                        st["no_turn"] = 0
                        back_off()
                        caught("stuck")
                        continue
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
            elif now - st["look_after"] > (SEARCH_LOOK_S if st["search_n"] else LOOK_S):
                # nothing in view after the pulse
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
                # speed up while not closing in (every BOOST_EVERY_S of driving)
                if st.get("boost_feet") is None:
                    st.update(boost_feet=feet, boost_t=st["drive_s"])
                elif st["drive_s"] - st["boost_t"] >= BOOST_EVERY_S:
                    if st["boost_feet"] - feet < CLOSING_IN and st["boost"] < BOOST_MAX:
                        st["boost"] = min(BOOST_MAX, st["boost"] + BOOST_STEP)
                        print(f"  not catching up ({st['boost_feet']:.0f} -> {feet:.0f} in)"
                              f" - top speed {CHASE_MAX + st['boost']:.2f}", flush=True)
                    st.update(boost_feet=feet, boost_t=st["drive_s"])
                top = CHASE_MAX + st.get("boost", 0.0)
                # full speed beyond SLOW_IN, then down in a straight line to CHASE_MIN at
                # HANDOFF_IN (blind finish from there)
                frac = (feet - HANDOFF_IN) / (SLOW_IN - HANDOFF_IN)
                want = CHASE_MIN + (top - CHASE_MIN) * max(0.0, min(1.0, frac))
                cur = max(CHASE_MIN, min(want, cur + RAMP * dt)) if want > cur else want
                turn = max(-TURN_MAX, min(TURN_MAX, KT * b))
                set_side("L", cur + turn)
                set_side("R", cur - turn)
        else:                                    # wait
            all_off()
            cur = 0.0
            if now < st["paused_until"]:
                pass
            elif fresh and (feet >= STOP_LENS_IN + MOVED_IN or abs(b) > SPIN_START_DEG):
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
                       "pausing after a catch")
                print(f"  waiting: {why}  (bearing {b if b is not None else 0:+.0f})",
                      flush=True)
        if now - last_log > 0.5 and st["state"] in ("track", "blind"):
            last_log = now
            print(f"  {st['state']} bearing {b:+5.1f}  feet {feet:5.1f} in  age {age:.2f} s  "
                  f"duty {cur:.2f}  travel {total['m']:.2f} m", flush=True)
        time.sleep(0.02)



def cur_driving(st, cur):
    """Forward drive is on: blind runs at CHASE_MIN, track at cur (0 while holding still)."""
    return st["state"] == "blind" or cur >= CHASE_MIN


def on_sigint(signum, frame):
    all_off()
    raise KeyboardInterrupt


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    if kind not in ("come", "chase"):
        sys.exit("usage: drive.py come|chase   (child of head_voice.py)")
    signal.signal(signal.SIGINT, on_sigint)
    signal.signal(signal.SIGTERM, on_sigint)
    try:
        {"come": come, "chase": chase}[kind]()
    except KeyboardInterrupt:
        print("RESULT stopped", flush=True)
    finally:
        all_off()
        time.sleep(0.3)                  # coast, then count it as travel too
        odometry()
        for dev in devices:
            dev.close()
        print(f"  total travel {total['m']:.2f} m", flush=True)


if __name__ == "__main__":
    main()
