#!/usr/bin/env python3
"""Stereo distance to detected objects: match each Hailo detection between the two
cameras and range it from the horizontal disparity. Streams the boxes with distances at
http://robot.local:8000/ and prints them on the console.

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/stereo_range.py [threshold]          range (default 0.4)
    bash tests/run.sh tests/stereo_range.py --cal METRES [label]  calibrate, then exits

Calibrate once: put ONE object (default: any label) on the robot's centre line at a
tape-measured distance (lens plane to object), run --cal with that distance. It averages
the disparity and saves the offset to tests/stereo_cal.json (on the Pi, not in git).

Model:  Z = F_PX * BASELINE / (d - D0)
  d   = x_left - x_right of the matched box centres (px, 1280-wide frame)
  D0  = disparity of an object at infinity: the cameras are not exactly parallel, so a
        far wall still shows a few tens of px. Measured by --cal.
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

F_PX = 546.0        # imx708 wide: 2.75 mm / 1.4 um = 1964 px at 4608 wide -> x 1280/4608
BASELINE_M = 0.150  # CAM_BASELINE = 150 in hardware/phase_1/chassis_v3.scad (cams at +-75)
W = cam_detect.SIZE[0]
CAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stereo_cal.json")
CAL_SAMPLES = 30


def load_d0():
    try:
        with open(CAL_FILE) as f:
            return float(json.load(f)["d0"])
    except (OSError, ValueError, KeyError):
        return None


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
    if args and args[0] == "--cal":
        z = float(args[1])
        label = args[2] if len(args) > 2 else None
        print(f"Calibrating at {z} m on {label or 'any single object'}...")
        cam_detect.run(thresh=0.4, report=cal_report(z, label), period=0.2)
    else:
        d0 = load_d0()
        if d0 is None:
            print("No calibration yet - ranging with D0=0 (will read short). Run --cal first.")
            d0 = 0.0
        else:
            print(f"Calibration D0={d0:.1f}px from {CAL_FILE}")
        cam_detect.run(thresh=float(args[0]) if args else 0.4,
                       report=range_report(d0), period=1.0)
