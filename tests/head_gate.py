#!/usr/bin/env python3
"""Head gate: is someone's face in the binocular view, close to the robot?

Touches no motor GPIO and does not use the Hailo. Run through the wrapper:

    bash tests/run.sh tests/head_gate.py [MAX_IN]        (default 40 in)

Prints one line per check (every PERIOD s):
    HEAD 23.5        a face is in both cameras, 23.5 in from the lenses
    NOHEAD ...       nobody qualifies, with the reason
Stream with the face boxes at http://robot.local:8000/ ("HEAD 24in" on the one that
qualifies). Other scripts import it: start() opens the cameras and the detection thread,
`state` always holds the latest result, shutdown() closes everything (head_voice.py).

Face DETECTION only (no recognition, nothing stored): OpenCV YuNet on the CPU, on each
camera's full 1280x720 frame (Dec 5 2026: the 640x360 stream made a face at 20 ft ~9 px
wide, below what YuNet finds; full res doubles that, for "see me" across a room). A HEAD is a face matched in BOTH cameras whose stereo
range is <= MAX_IN. Eyes/nose/mouth must be visible, so legs never count. Faces that have
not moved for STATIC_S are pictures and are ignored (StillFilter).
Matching (match_faces): same height band, similar size, and POSITIVE disparity (the face
must sit further right in the left camera). stereo_range.match pairs by height only, which
on Dec 5 2026 let background "faces" (2-3 per camera with nobody there) pair with each
other or steal the real face's partner -> "too far inf" and flicker.

History: Dec 5 2026 v1 used Hailo "person" boxes and required the top of the box inside the
frame to tell a head from legs. It never passed: the cameras sit ~4 in off the floor, so at
35 in the frame top is only ~27 in up and a kneeling person's head is above it (box top at
y=0 in every reading, 33-70 in). The Hailo-10H has no face model on this card (scrfd and
personface are Hailo-8L only), hence YuNet on the CPU. First YuNet run: HEAD 12.8-15.6 in.

Model (once):  ~/models/face/face_detection_yunet_2023mar.onnx  (OpenCV >= 4.8)
Camera 0 = robot RIGHT, camera 1 = robot LEFT; both mounted upside down.
"""
import math
import os
import sys
import threading
import time

import cv2
from libcamera import Transform, controls
from picamera2 import MappedArray, Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

import cam_detect   # MJPEG server, box drawing, detections dict
import stereo_range

DET_MODEL = os.path.expanduser("~/models/face/face_detection_yunet_2023mar.onnx")
MAX_IN = 40.0
MAIN = cam_detect.SIZE          # 1280x720: stereo calibration is in these pixels
PAD = 6                         # boxes are drawn this far OUTSIDE the face, because
                                # detection runs on the same frame the stream draws on
DET_SCORE = 0.5                 # was 0.7; Dec 11 2026 nothing was found beyond ~6 ft.
                                # The still-face filter now keeps paintings out instead.
PERIOD = 0.5
SIZE_RATIO = 1.4                # left/right face widths must agree within this factor
STATIC_S = 3.0                  # a face that has not moved for this long is a picture
                                # (short: the users are a 3 and a 5 year old, who never
                                # hold still - owner, Dec 5 2026)
DY_OFFSET = 50                  # px: the same face sits ~50 px higher/lower in one camera
                                # than the other at every distance (Dec 5 2026: dy 50, 52,
                                # 50 at disparities 36-58) - one camera is pitched ~4 deg
                                # relative to the other (board play in its slot). Vertical
                                # only, so stereo RANGE is unaffected. The height check allows
                                # this much on top of its normal tolerance; the signed value
                                # is printed (dy) so it can be narrowed to one side later.
STATIC_TOL = 0.15               # "not moved": centre within max(10 px, this x face width)

# Latest result, updated every frame pair by the detection thread.
#   head: inches to the nearest qualifying face, or None
#   reason: why not, when head is None ("faces L1 R0: ...")
#   t: time.time() of that result
state = {"head": None, "reason": "starting", "t": 0.0}


def faces(det, img):
    _, found = det.detect(img)
    out = []
    for f in [] if found is None else found:
        x, y, w, h = (float(v) for v in f[:4])
        out.append(("face", float(f[-1]), (int(x), int(y), int(x + w), int(y + h))))
    return out


class StillFilter:
    """Per-camera: ignore faces that have not moved for STATIC_S - paintings and photos.
    Dec 5 2026: two painted faces on the wall (a woman + child canvas, a portrait) showed
    up as 1-3 'faces' per camera with nobody there; with a 25 ft range they would range at
    ~10-12 ft and answer "yes". A real person, above all a small child, keeps moving.
    Tracks follow a face from frame to frame; the clock restarts whenever its centre moves
    more than the tolerance from where the clock started (the anchor)."""

    def __init__(self):
        self.tracks = []          # {"anchor": box, "box": box, "since": t, "last": t}

    @staticmethod
    def _centre(b):
        return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2

    def split(self, found, now):
        """found: [(label, score, box)] -> (moving, still) lists of the same tuples."""
        moving, still = [], []
        for item in found:
            box = item[2]
            cx, cy = self._centre(box)
            w = box[2] - box[0]
            near = None
            for t in self.tracks:
                tx, ty = self._centre(t["box"])
                if abs(cx - tx) < 0.6 * w and abs(cy - ty) < 0.6 * w and t["last"] != now:
                    near = t
                    break
            if near is None:
                near = {"anchor": box, "box": box, "since": now, "last": now}
                self.tracks.append(near)
            ax, ay = self._centre(near["anchor"])
            if max(abs(cx - ax), abs(cy - ay)) > max(10, STATIC_TOL * w):
                near["anchor"], near["since"] = box, now          # it moved: restart clock
            near["box"], near["last"] = box, now
            (still if now - near["since"] >= STATIC_S else moving).append(item)
        self.tracks = [t for t in self.tracks if now - t["last"] < 2.0]
        return moving, still


def match_faces(dets, d0):
    """Pair left/right faces: similar height and size, positive disparity. Returns
    [(li, ri, disparity)], best pairs first, each face used once."""
    cands = []
    for li, (_, _, (x0, y0, x1, y1)) in enumerate(dets[1]):
        if stereo_range.clipped((x0, y0, x1, y1)):
            continue
        lw, lh, lx, ly = x1 - x0, y1 - y0, (x0 + x1) / 2, (y0 + y1) / 2
        for ri, (_, _, (a0, b0, a1, b1)) in enumerate(dets[0]):
            if stereo_range.clipped((a0, b0, a1, b1)):
                continue
            rw, rx, ry = a1 - a0, (a0 + a1) / 2, (b0 + b1) / 2
            disp = lx - rx
            ratio = max(lw, rw) / max(1, min(lw, rw))
            dy = abs(ly - ry)
            if disp <= d0 + 1 or ratio > SIZE_RATIO or dy > DY_OFFSET + max(20, 0.5 * lh):
                continue
            cands.append((abs(dy - DY_OFFSET) / max(1, lh) + (ratio - 1), li, ri, disp))
    pairs, used_l, used_r = [], set(), set()
    for _, li, ri, disp in sorted(cands):
        if li not in used_l and ri not in used_r:
            used_l.add(li)
            used_r.add(ri)
            pairs.append((li, ri, disp))
    return pairs


def check(dets, d0, n_still=0):
    """Return ((z_in, li, ri), None) for the nearest qualifying face, else (None, reason).
    dets holds only MOVING faces; n_still = how many still ones (pictures) were dropped."""
    best, why = None, []
    for li, ri, disp in match_faces(dets, d0):
        z_in = stereo_range.distance(disp, d0) / 0.0254
        if z_in > MAX_IN:
            why.append("too far " + ("(very)" if math.isinf(z_in) else f"{z_in:.0f}in"))
        elif best is None or z_in < best[0]:
            best = (z_in, li, ri)
    if best:
        return best, None
    n_l, n_r = len(dets[1]), len(dets[0])
    if not why and n_l and n_r:
        why.append("no face matched in both cameras (" + biggest_pair(dets, d0) + ")")
    reason = "; ".join(why) or ("no face matched in both cameras" if n_l or n_r
                                else "only still faces (pictures)" if n_still
                                else "no face seen")
    sizes = " ".join(f"{side}w" + ",".join(str(b[2] - b[0]) for _, _, b in dets[i])
                     for side, i in (("L", 1), ("R", 0)) if dets[i])
    return None, (f"faces L{n_l} R{n_r} (+{n_still} still): {reason}"
                  + (f" [{sizes}]" if sizes else ""))


def biggest_pair(dets, d0):
    """Diagnostics for a rejected match: the largest face in each camera (a close person's
    real face is the biggest thing YuNet finds) and each test match_faces applies."""
    (lx0, ly0, lx1, ly1) = max((d[2] for d in dets[1]), key=lambda b: b[2] - b[0])
    (rx0, ry0, rx1, ry1) = max((d[2] for d in dets[0]), key=lambda b: b[2] - b[0])
    lw, rw, lh = lx1 - lx0, rx1 - rx0, ly1 - ly0
    disp = (lx0 + lx1) / 2 - (rx0 + rx1) / 2
    dy = (ly0 + ly1) / 2 - (ry0 + ry1) / 2          # signed: + = lower in the LEFT camera
    ratio = max(lw, rw) / max(1, min(lw, rw))
    clip = [n for n, b in (("L", (lx0, ly0, lx1, ly1)), ("R", (rx0, ry0, rx1, ry1)))
            if stereo_range.clipped(b)]
    return (f"biggest: L w{lw} x{lx0}-{lx1}, R w{rw} x{rx0}-{rx1}; disp {disp:.0f} "
            f"(need >{d0 + 1:.0f}), size ratio {ratio:.2f} (max {SIZE_RATIO}), "
            f"dy {dy:+.0f} (max +-{DY_OFFSET + max(20, 0.5 * lh):.0f})"
            + (f", clipped {'+'.join(clip)}" if clip else ""))


def make_drawer(idx):
    def draw(request):
        with MappedArray(request, "main") as m:
            for label, _, (x0, y0, x1, y1) in cam_detect.detections[idx]:
                cv2.rectangle(m.array, (x0 - PAD, y0 - PAD), (x1 + PAD, y1 + PAD),
                              (0, 255, 0, 0), 2)
                cv2.putText(m.array, label, (x0 - PAD, max(y0 - PAD - 6, 14)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0, 0), 2)
    return draw


def grab(cam):
    return cv2.cvtColor(cam.capture_array("main"), cv2.COLOR_BGRA2BGR)


def loop(cams, d0, stop, quiet):
    det = cv2.FaceDetectorYN.create(DET_MODEL, "", MAIN, DET_SCORE)
    filters = {0: StillFilter(), 1: StillFilter()}
    last = 0.0
    while not stop.is_set():
        dets, still = {}, {}
        for i in (0, 1):
            dets[i], still[i] = filters[i].split(faces(det, grab(cams[i])), time.time())
        best, reason = check(dets, d0, len(still[0]) + len(still[1]))
        if best:
            z_in, li, ri = best
            lb, rb = dets[1][li][2], dets[0][ri][2]
            reason = f"dy {(lb[1] + lb[3]) / 2 - (rb[1] + rb[3]) / 2:+.0f}"   # signed offset
            for side, idx in ((1, li), (0, ri)):
                _, s, box = dets[side][idx]
                dets[side][idx] = (f"HEAD {z_in:.0f}in", s, box)
        state.update(head=best[0] if best else None, reason=reason, t=time.time())
        cam_detect.detections.update(                 # drawn on the stream
            {i: dets[i] + [("still", s, b) for _, s, b in still[i]] for i in (0, 1)})
        if not quiet and time.time() - last >= PERIOD:
            last = time.time()
            print(f"HEAD {best[0]:.1f}  ({reason})" if best else f"NOHEAD  {reason}",
                  flush=True)


def start(quiet=False):
    """Open both cameras + the stream outputs and start detection. Returns a handle for
    shutdown(). The caller runs cam_detect.Server(...).serve_forever() if it wants the
    web stream."""
    if not os.path.isfile(DET_MODEL):
        sys.exit(f"missing model: {DET_MODEL}")
    d0 = stereo_range.load_cal()
    if d0 is None:
        sys.exit("no stereo calibration - run stereo_range.py --fit first")
    cams = []
    for i in (0, 1):
        cam = Picamera2(i)
        cam.configure(cam.create_video_configuration(
            main={"size": MAIN, "format": "XRGB8888"},
            transform=Transform(hflip=1, vflip=1),
            # FIXED focus at ~2 m (0.5 dioptre): sharp from ~1 m to the far wall. NOT
            # continuous AF: Dec 11 2026 snapshots showed the LEFT camera hazy/soft with
            # the speaker (2 in ahead of the lenses, beside that camera) blurred into the
            # right edge of its view - continuous AF can lock onto that near object.
            # Fixed focus also keeps the stereo scale steady (no focus breathing).
            controls={"AfMode": controls.AfModeEnum.Manual, "LensPosition": 0.5}))
        cam.pre_callback = make_drawer(i)
        out = cam_detect.StreamingOutput()
        cam.start_recording(MJPEGEncoder(), FileOutput(out))
        cam_detect.outputs[f"/cam{i}.mjpg"] = out
        cams.append(cam)
    stop = threading.Event()
    worker = threading.Thread(target=loop, args=(cams, d0, stop, quiet), daemon=True)
    worker.start()
    return cams, stop, worker


def shutdown(handle):
    cams, stop, worker = handle
    stop.set()
    worker.join(timeout=2)
    for cam in cams:
        cam.stop_recording()
        cam.close()


def main():
    global MAX_IN
    if len(sys.argv) > 1:
        MAX_IN = float(sys.argv[1])
    handle = start()
    print(f"Head gate: face in both cameras, <= {MAX_IN:.0f} in. "
          f"Stream at http://robot.local:{cam_detect.PORT}/ (Ctrl-C to stop)", flush=True)
    try:
        cam_detect.Server(("", cam_detect.PORT), cam_detect.Handler).serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown(handle)


if __name__ == "__main__":
    main()
