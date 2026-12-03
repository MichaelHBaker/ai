#!/usr/bin/env python3
"""Stereo distance to detected objects: match each Hailo detection between the two
cameras and range it from the horizontal disparity. Streams the boxes with distances at
http://robot.local:8000/ and prints them on the console.

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/stereo_range.py [threshold]          range (default 0.4)
    bash tests/run.sh tests/stereo_range.py --cal METRES [label]  one-point cal, exits
    bash tests/run.sh tests/stereo_range.py --fit Z1 D1 Z2 D2 [Z3 D3 ...]  (no camera)

Model:  Z = F_PX * BASELINE / (d - D0)
  d   = x_left - x_right of the matched box centres (px, 1280-wide frame)
  D0  = disparity of an object at infinity (0 if the cameras were perfectly parallel)
  F_PX = effective focal length in px. The datasheet value (546) proved wrong, so both
        F_PX and D0 are fitted from two tape-measured distances with --fit and saved to
        tests/stereo_cal.json (on the Pi, not in git). --cal re-fits D0 only.

Dec 3 2026 fit: bottle 1.33 m -> d 84.0 px, person 2.44 m -> d 47.5 px
  => F_PX ~711, D0 ~3.8 px (cameras nearly parallel).
Camera 0 = robot RIGHT, camera 1 = robot LEFT.
"""
import _thread
import json
import math
import os
import statistics
import sys
import time

import cam_detect

F_PX = 546.0        # datasheet guess (2.75 mm / 1.4 um, x 1280/4608); replaced by stereo_cal.json
BASELINE_M = 0.150  # CAM_BASELINE = 150 in hardware/phase_1/chassis_v3.scad (cams at +-75)
W = cam_detect.SIZE[0]
CAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stereo_cal.json")
CAL_SAMPLES = 30


POINTS = None   # [(disparity_px, 1/Z)] sorted by disparity, from the cal file


def load_cal():
    """Return d0 from the cal file and set F_PX / POINTS from it; None if no cal."""
    global F_PX, POINTS
    try:
        with open(CAL_FILE) as f:
            cal = json.load(f)
        F_PX = float(cal.get("f_px", F_PX))
        pts = cal.get("points") or []
        POINTS = sorted((d, 1 / z) for z, d in pts) if len(pts) >= 2 else None
        return float(cal["d0"])
    except (OSError, ValueError, KeyError):
        return None


def fit(*vals):
    """Points Z1 D1 Z2 D2 [Z3 D3 ...]. Least-squares d = K/Z + D0 gives F_PX (for bearing)
    and D0; ranging itself interpolates between the measured points in 1/Z, so each
    point is hit exactly - the wide lens's barrel distortion makes a single K read long
    up close (Dec 3 2026: 0.6 in gap instead of 2 in after a 0.44 m hand-off)."""
    pts = [(vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 2)]
    if len(pts) < 2:
        sys.exit("--fit needs at least two Z D pairs")
    u = [1 / z for z, _ in pts]
    d = [dd for _, dd in pts]
    mu, md = sum(u) / len(u), sum(d) / len(d)
    k = sum((a - mu) * (b - md) for a, b in zip(u, d)) / sum((a - mu) ** 2 for a in u)
    d0 = md - k * mu
    f_px = k / BASELINE_M
    with open(CAL_FILE, "w") as f:
        json.dump({"d0": d0, "f_px": f_px, "baseline_m": BASELINE_M,
                   "points": [list(p) for p in pts],
                   "date": time.strftime("%Y-%m-%d %H:%M")}, f, indent=2)
    print(f"FIT: F_PX={f_px:.1f}  D0={d0:.1f}px  over {len(pts)} points (saved {CAL_FILE})")
    for z, dd in pts:
        print(f"  {z:.3f} m: d={dd:.1f}px, single-K model says {k / (dd - d0):.3f} m")


EDGE_PX = 8   # a box this close to the left/right frame edge is cut off by it


def clipped(box):
    """True if the object runs off the left or right edge: its box centre then sits in a
    different place on the object in each camera, so the disparity is meaningless (seen
    Dec 3 2026: a bed beside the robot ranged at 5 m)."""
    return box[0] <= EDGE_PX or box[2] >= W - EDGE_PX


def match(dets):
    """Pair left/right detections with the same label and a similar vertical centre.
    Returns [(label, left_index, right_index, disparity_px, mean_x)]."""
    left, right = dets[1], dets[0]
    used, pairs = set(), []
    for li, (lab, _, (x0, y0, x1, y1)) in enumerate(left):
        if clipped((x0, y0, x1, y1)):
            continue
        lx, ly, lh = (x0 + x1) / 2, (y0 + y1) / 2, y1 - y0
        best = None
        for ri, (rlab, _, (a0, b0, a1, b1)) in enumerate(right):
            if rlab != lab or ri in used or clipped((a0, b0, a1, b1)):
                continue
            rx, ry = (a0 + a1) / 2, (b0 + b1) / 2
            dy = abs(ly - ry)
            if dy > max(20, 0.5 * lh):
                continue
            if best is None or dy < best[0]:
                best = (dy, ri, lx - rx, (lx + rx) / 2)
        if best:
            used.add(best[1])
            pairs.append((lab, li, best[1], best[2], best[3]))
    return pairs


def distance(d, d0):
    if POINTS:   # piecewise-linear in 1/Z through the calibration points
        p = POINTS
        i = 0
        while i < len(p) - 2 and d > p[i + 1][0]:
            i += 1
        (da, ua), (db, ub) = p[i], p[i + 1]
        inv = ua + (d - da) * (ub - ua) / (db - da)
        return 1 / inv if inv > 1e-3 else math.inf
    eff = d - d0
    return F_PX * BASELINE_M / eff if eff > 1 else math.inf


def bearing(x):
    """Degrees, positive = robot right (centre-of-image approximation)."""
    return math.degrees(math.atan((x - W / 2) / F_PX))


def range_report(d0):
    def report(dets):
        pairs = match(dets)
        lines = []
        for lab, li, ri, d, x in pairs:
            z = distance(d, d0)
            b = bearing(x)
            ztxt = f"{z:.2f} m" if z < 50 else "far"
            for side, idx in ((1, li), (0, ri)):
                _, s, box = dets[side][idx]
                dets[side][idx] = (f"{lab} {ztxt}", s, box)
            lines.append(f"{lab:>12}  d={d:6.1f}px  {ztxt:>8}  "
                         f"{abs(b):4.1f} deg {'right' if b >= 0 else 'left'}")
        print("\n".join(lines) if lines else "  (no object seen by both cameras)", flush=True)
        print("-" * 50, flush=True)
    return report


def cal_report(z_true, label):
    samples = []

    def report(dets):
        if len(samples) >= CAL_SAMPLES:
            return          # already saved; waiting for the main thread to stop
        pairs = [p for p in match(dets) if label in (None, p[0])]
        if len(pairs) != 1:
            print(f"  need exactly one matched {label or 'object'}, see {len(pairs)}", flush=True)
            return
        samples.append(pairs[0][3])
        print(f"  {pairs[0][0]} d={pairs[0][3]:.1f}px  ({len(samples)}/{CAL_SAMPLES})", flush=True)
        if len(samples) >= CAL_SAMPLES:
            d = statistics.median(samples)
            d0 = d - F_PX * BASELINE_M / z_true
            with open(CAL_FILE, "w") as f:
                json.dump({"d0": d0, "d_at_cal": d, "z_cal_m": z_true, "f_px": F_PX,
                           "baseline_m": BASELINE_M, "label": pairs[0][0],
                           "date": time.strftime("%Y-%m-%d %H:%M")}, f, indent=2)
            print(f"\nCAL DONE: median d={d:.1f}px at {z_true} m -> D0={d0:.1f}px "
                  f"(saved {CAL_FILE})", flush=True)
            _thread.interrupt_main()
    return report


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--fit":
        fit(*map(float, args[1:]))
    elif args and args[0] == "--cal":
        load_cal()      # keep a fitted F_PX; re-fit D0 only
        z = float(args[1])
        label = args[2] if len(args) > 2 else None
        print(f"Calibrating at {z} m on {label or 'any single object'}...")
        cam_detect.run(thresh=0.4, report=cal_report(z, label), period=0.2)
    else:
        d0 = load_cal()
        if d0 is None:
            print("No calibration yet - ranging with D0=0 (will read short). Run --cal first.")
            d0 = 0.0
        else:
            print(f"Calibration F_PX={F_PX:.1f} D0={d0:.1f}px from {CAL_FILE}")
        cam_detect.run(thresh=float(args[0]) if args else 0.4,
                       report=range_report(d0), period=1.0)
