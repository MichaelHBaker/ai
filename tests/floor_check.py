#!/usr/bin/env python3
"""Stereo FLOOR CHECK: finds anything standing up from the floor in front of the robot -
chair bases, table legs, a bin, toys, walls - that the Hailo detector has no class for.

Owner, Dec 11 2026: the chase ran into things; "do as much as you can with the cameras".

How: the floor is a plane, so one fixed warp (a homography, H_FILE) maps the floor as the
RIGHT camera (cam 0) sees it onto the LEFT camera's (cam 1) view. Warp the left picture
back with it: the FLOOR lines up pixel for pixel, anything sticking up from the floor does
not (it is at a different depth than the floor behind it), so it shows as a difference.
Differences are measured on locally normalised, blurred pictures (exposure and the softer
left lens differ), averaged over cells; a cell over CELL_T is "not floor".
Each column of cells reports its NEAREST such cell (lowest row = where the thing meets the
floor), as a box in RIGHT-camera MAIN pixels, so the chase's corridor check
(come_home.blocked) treats it like any Hailo object: distance from the bottom row with
head_gate.feet_in, bearing from the columns.

Calibrate (robot still, pointed at ~6 ft of CLEAR floor, nothing in view):
    the service running:  python3 tests/floor_check.py --cal-stream     (grabs both views)
    or from two saved frames: python3 tests/floor_check.py --cal RIGHT.jpg LEFT.jpg
Saves tests/floor_cal.npy (Pi only, like stereo_cal.json). Dec 11 2026 first fit: ECC
correlation 0.89, bare carpet cells 0.05-0.31, chair legs / balls / a stand 0.5-0.9;
27 ms per check on the Pi 5 (run in head_gate's face loop on the same two pictures).

Limits: the two cameras are not synchronised (up to ~17 ms apart), so while the robot
TURNS the floor does not line up - only use it while still or driving straight. Shiny or
patterned floors with big flat pictures on them (a rug edge) are fine: they are floor.
"""
import os
import sys

import cv2
import numpy as np

H_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "floor_cal.npy")
MAIN = (1280, 720)
TOP_ROW = 400            # rows above this are beyond ~12 ft (or not floor): not checked
SCALE = 0.5              # work at half resolution
CELL = 16                # cell size, half-res px (32 full-res)
CELL_T = 0.46            # mean normalised difference: carpet 0.05-0.31 (0.44 seen Dec 12), objects 0.5-0.9
MIN_CELLS = 1            # far objects are one cell tall (a ball at 8 ft)
# The NEAR floor is noisier (Dec 12 2026, bare carpet, robot still: cells 0.2-0.48 at rows
# 576-670, 0.3-0.75 in the bottom row; the chase sat "blocked" by them for 30 s). A real
# object that close also shows in the rows above it, so it is still found.
NEAR_T = ((672, 0.80), (576, 0.55))   # (from MAIN row, threshold), lowest first
# ...and still 0.5-0.6 cells moved around with the robot (12:58, chase "blocked" at 18 in
# for 40 s on open carpet). Anything standing up that near is several cells tall, so from
# STACK_ROW down a hot cell also needs the cell ABOVE it over CELL_T.
STACK_ROW = 512


def _norm(img):
    f = cv2.GaussianBlur(img.astype(np.float32), (0, 0), 1.5)
    mu = cv2.blur(f, (21, 21))
    sd = np.sqrt(np.maximum(cv2.blur((f - mu) ** 2, (21, 21)), 0)) + 4
    return (f - mu) / sd


def _gray(img):
    if img.ndim == 3:
        return cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY)
    return img


class FloorCheck:
    def __init__(self, h=None):
        h = np.load(H_FILE) if h is None else h
        s = np.diag([SCALE, SCALE, 1.0])
        self.h = (s @ h @ np.linalg.inv(s)).astype(np.float32)   # half-res R -> half-res L
        self.size = (int(MAIN[0] * SCALE), int(MAIN[1] * SCALE))
        ones = np.full(self.size[::-1], 255, np.uint8)
        self.valid = cv2.warpPerspective(ones, self.h, self.size,
                                         flags=cv2.WARP_INVERSE_MAP) == 255
        self.valid = cv2.erode(self.valid.astype(np.uint8), np.ones((9, 9))) > 0
        self.valid[: int(TOP_ROW * SCALE)] = False

    def diff(self, right, left):
        r = cv2.resize(_gray(right), self.size, interpolation=cv2.INTER_AREA)
        l = cv2.resize(_gray(left), self.size, interpolation=cv2.INTER_AREA)
        lw = cv2.warpPerspective(l, self.h, self.size, flags=cv2.WARP_INVERSE_MAP)
        d = np.abs(_norm(r) - _norm(lw))
        d[~self.valid] = 0
        return d

    def obstacles(self, right, left, exclude=()):
        """-> [(x0, y0, x1, y1)] RIGHT-camera MAIN px, one per column of cells holding
        something that is not floor; y1 = its lowest (nearest) hot cell. exclude: boxes
        (MAIN px) to ignore - the people (the player's legs are not an obstacle)."""
        d = self.diff(right, left)
        h, w = d.shape
        nr, nc = h // CELL, w // CELL
        cells = d[: nr * CELL, : nc * CELL].reshape(nr, CELL, nc, CELL)
        vmask = self.valid[: nr * CELL, : nc * CELL].reshape(nr, CELL, nc, CELL)
        cnt = vmask.sum(axis=(1, 3))
        mean = cells.sum(axis=(1, 3)) / np.maximum(cnt, 1)
        thr = np.full((nr, 1), CELL_T, np.float32)
        for row, t in NEAR_T[::-1]:
            thr[int(row * SCALE) // CELL:] = t
        full = cnt > CELL * CELL * 0.6
        hot = (mean > thr) & full
        r0 = int(STACK_ROW * SCALE) // CELL
        above = np.zeros_like(hot)
        above[1:] = (mean[:-1] > CELL_T) & full[:-1]
        hot[r0:] &= above[r0:]
        for x0, y0, x1, y1 in exclude:
            c0, c1 = int(x0 * SCALE) // CELL, int(np.ceil(x1 * SCALE / CELL))
            r0, r1 = int(y0 * SCALE) // CELL, int(np.ceil(y1 * SCALE / CELL))
            hot[max(0, r0 - 1): r1 + 1, max(0, c0 - 1): c1 + 1] = False
        out = []
        f = CELL / SCALE
        for c in range(nc):
            rows = np.nonzero(hot[:, c])[0]
            if len(rows) < MIN_CELLS:
                continue
            # nearest stack of at least MIN_CELLS consecutive hot cells
            for r in rows[::-1]:
                if all(hot[r - k, c] for k in range(MIN_CELLS) if r - k >= 0) and r >= MIN_CELLS - 1:
                    # bottom + half a cell: the object's foot is usually in the next
                    # (diluted, not hot) cell - err toward NEARER (Dec 11 2026: a ball at
                    # ~33 in read 39 without it)
                    out.append((int(c * f), int((r - MIN_CELLS + 1) * f), int((c + 1) * f),
                                min(MAIN[1] - 1, int((r + 1.5) * f))))
                    break
        return out


def fit(right, left):
    """ECC fit of the floor homography, started from the parallel-camera model
    (disparity = B/h x (row - horizon), vertical offset searched)."""
    r, l = _gray(right), _gray(left)
    hh, ww = r.shape
    v0, k, d0 = 354.0, 0.15 / 0.216, 3.0
    best = None
    rb = cv2.GaussianBlur(r, (0, 0), 2).astype(np.float32)
    lb = cv2.GaussianBlur(l, (0, 0), 2).astype(np.float32)
    for dy in range(-100, 101, 5):
        h0 = np.array([[1, k, d0 - k * v0], [0, 1, dy], [0, 0, 1]], np.float32)
        lw = cv2.warpPerspective(lb, h0, (ww, hh), flags=cv2.WARP_INVERSE_MAP)
        a, b = rb[480:700], lw[480:700]
        ok = b > 0
        c = np.corrcoef(a[ok], b[ok])[0, 1]
        if best is None or c > best[0]:
            best = (c, h0)
    mask = np.zeros_like(r)
    mask[450:715, 20:ww - 20] = 255
    h = best[1]
    cc = 0.0
    for blur in (5, 1):
        cc, h = cv2.findTransformECC(rb, lb, h, cv2.MOTION_HOMOGRAPHY,
                                     (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6),
                                     mask, blur)
    return h, cc


def grab_stream(i):
    import urllib.request
    r = urllib.request.urlopen(f"http://localhost:8000/cam{i}.mjpg", timeout=10)
    buf = b""
    while True:
        buf += r.read(4096)
        a = buf.find(b"\xff\xd8")
        b = buf.find(b"\xff\xd9", a)
        if a >= 0 and b > 0:
            return cv2.imdecode(np.frombuffer(buf[a:b + 2], np.uint8), cv2.IMREAD_GRAYSCALE)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] in ("--cal", "--cal-stream", "--test"):
        if sys.argv[1] == "--cal-stream":
            right, left = grab_stream(0), grab_stream(1)
        else:
            right, left = cv2.imread(sys.argv[2], 0), cv2.imread(sys.argv[3], 0)
        if sys.argv[1] != "--test":
            h, cc = fit(right, left)
            print(f"ECC correlation {cc:.3f} (Dec 11 2026 fit: 0.89)")
            if cc < 0.7:
                sys.exit("poor fit - is the floor clear and in view? not saved")
            np.save(H_FILE, h)
            print(f"saved {H_FILE}")
        fc = FloorCheck()
        for box in fc.obstacles(right, left):
            dist = 6139.0 / (box[3] - 354) if box[3] > 359 else 999   # head_gate FEET fit
            print(f"  not floor: x {box[0]}-{box[2]}, rows {box[1]}-{box[3]} -> "
                  f"{dist:.0f} in")
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main()
