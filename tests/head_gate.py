#!/usr/bin/env python3
"""Head gate: is someone's head in the binocular view, close to the robot?

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/head_gate.py [MAX_IN]        (default 40 in)

Prints one line per check (every PERIOD s):
    HEAD 23.5        a head is in both cameras, 23.5 in from the lenses
    NOHEAD ...       nobody qualifies, with the reason (persons seen per camera, and
                     why each matched one was rejected)
voice_bottle.py runs this as a child process and reads those lines; stream at
http://robot.local:8000/ shows the boxes ("HEAD 24in" on the one that qualifies).

No face model: Hailo "person" detections (same yolov8m as cam_detect), and a person
counts as a HEAD when
  - it is matched in BOTH cameras (stereo_range.match: same label, similar height, not
    cut off by the left/right frame edge), and
  - the TOP of its box is inside the frame in both cameras. A standing adult near the
    robot shows only legs, which always run off the top of the frame; a head put down
    at camera level has its top visible. This is what tells "head" from "shins".
  - stereo range <= MAX_IN.
Camera 0 = robot RIGHT, camera 1 = robot LEFT.
"""
import sys

import cam_detect
import stereo_range

MAX_IN = float(sys.argv[1]) if len(sys.argv) > 1 else 40.0
THRESH = 0.4
PERIOD = 0.5
TOP_EDGE_PX = 8     # box top this close to the frame top = cut off (legs of a standing person)


def head_report(d0):
    def report(dets):
        best = None
        why = []                              # reasons a person was rejected, for NOHEAD
        n_l = sum(1 for d in dets[1] if d[0] == "person")
        n_r = sum(1 for d in dets[0] if d[0] == "person")
        for lab, li, ri, disp, _ in stereo_range.match(dets):
            if lab != "person":
                continue
            lbox, rbox = dets[1][li][2], dets[0][ri][2]
            z_in = stereo_range.distance(disp, d0) / 0.0254
            if lbox[1] <= TOP_EDGE_PX or rbox[1] <= TOP_EDGE_PX:
                why.append(f"top cut off (L y0={lbox[1]}, R y0={rbox[1]}, {z_in:.0f}in)")
                continue                      # top cut off: legs/body, not a head
            if z_in > MAX_IN:
                why.append(f"too far {z_in:.0f}in")
                continue
            if best is None or z_in < best[0]:
                best = (z_in, li, ri)
        if best:
            z_in, li, ri = best
            for side, idx in ((1, li), (0, ri)):
                _, s, box = dets[side][idx]
                dets[side][idx] = (f"HEAD {z_in:.0f}in", s, box)
            print(f"HEAD {z_in:.1f}", flush=True)
        else:
            detail = "; ".join(why) or ("no person matched in both cameras"
                                        if n_l or n_r else "no person seen")
            # Starts with "NOHEAD", never "HEAD ", so voice_bottle can parse either way.
            print(f"NOHEAD  persons L{n_l} R{n_r}: {detail}", flush=True)
    return report


if __name__ == "__main__":
    d0 = stereo_range.load_cal()
    if d0 is None:
        sys.exit("no stereo calibration - run stereo_range.py --fit first")
    print(f"Head gate: person matched in both cameras, top of head in frame, "
          f"<= {MAX_IN:.0f} in", flush=True)
    cam_detect.run(thresh=THRESH, report=head_report(d0), period=PERIOD)
