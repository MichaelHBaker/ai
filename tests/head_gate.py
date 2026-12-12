#!/usr/bin/env python3
"""Head gate: is someone's face in the binocular view, close to the robot?

Touches no motor GPIO and does not use the Hailo. Run through the wrapper:

    bash tests/run.sh tests/head_gate.py [MAX_IN]        (default 40 in)
    bash tests/run.sh tests/head_gate.py enroll NAME     learn NAME's face, save, exit
    bash tests/run.sh tests/head_gate.py list            who is enrolled

ENROLL: the person kneels ~3 ft in front of the robot, looks at it and turns their head a
little; nobody else in view. 20 samples from the RIGHT camera (the sharper, better-aimed
one) taken 0.4 s apart while they are a HEAD (both cameras, moving). Faces are stored as
128-number SFace features in ~/faces/NAME.npy (mode 700, Pi only, NEVER in git: biometric
data, and enrolled people may be children - get their parents' OK). Delete one person:
rm ~/faces/NAME.npy ; everyone: rm -r ~/faces
RECOGNITION: each HEAD whose right-camera face is >= REC_MIN_W px wide (~4-6 ft) is
compared with every enrolled sample (cosine); >= MATCH names it. Smaller faces are still
detected and ranged, just not named.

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
import numpy as np
from libcamera import Transform, controls
from picamera2 import MappedArray, Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

import cam_detect   # MJPEG server, box drawing, detections dict
import stereo_range

DET_MODEL = os.path.expanduser("~/models/face/face_detection_yunet_2023mar.onnx")
REC_MODEL = os.path.expanduser("~/models/face/face_recognition_sface_2021dec.onnx")
FACES_DIR = os.path.expanduser("~/faces")
MATCH = 0.363                   # OpenCV's recommended SFace cosine threshold
REC_MIN_W = 70                  # px (1280-wide frame): smaller faces are not named
ENROLL_SAMPLES = 20
ENROLL_GAP_S = 0.4
REC_CAM = 0                     # RIGHT camera: sharper and not tilted (Dec 11 2026)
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
#   name: enrolled name of that face, or None (unknown, or too small to tell)
#   face_w: its width in px in the right camera
state = {"head": None, "reason": "starting", "t": 0.0, "name": None, "face_w": 0}
# Enrollment in progress (set by start_enroll); loop() fills samples. With autosave it saves
# them as NAME and sets "done" = path; without (the voice greeting) it leaves the array in
# "ready" and saves nothing until save_samples() is called with a confirmed name.
enroll = {"name": None, "samples": [], "last": 0.0, "done": None, "ready": None,
          "autosave": True}
reload = {"now": False}         # set -> loop() reloads the gallery on its next frame

# PEOPLE (whole bodies), Hailo yolov8m on the RIGHT camera only, so a person walking up
# STANDING - face above the frame, only legs/body visible - can be asked to kneel
# (owner, Dec 11 2026). Off (people["on"] False) if the Hailo can't be opened.
#   box: biggest person box (x0, y0, x1, y1) in MAIN pixels, or None
#   approach: that box grew >= APPROACH_GROW x in area within APPROACH_S (walking toward us)
#   standing_close: box top cut off at the frame top and box >= half the frame tall
PERSON_MODEL = cam_detect.DEFAULT_MODEL
PERSON_PERIOD = 0.2
# FEET distance (single camera, no sonar): the cameras sit low and the floor is flat, so
# the row of the feet (person box bottom) gives the distance: lens-to-feet inches =
# FEET_K / (row - FEET_V0). FEET_V0 = horizon row, FEET_K ~ lens height x focal px.
# Fitted Dec 11 2026 from two taped toe distances: 24 in -> row 610, 50 in -> row 477
# (the old 4 in x 720 px guess read them as 12 and 25 in). Effective lens height ~8.5 in.
# Feet leave the bottom of the frame closer than ~17 in, so come_home.py hands off to the
# encoders at HANDOFF_IN.
FEET_K = 6139.0
FEET_V0 = 354.0
PERSON_SCORE = 0.35             # was cam_detect's 0.5: legs-only views scored below it
APPROACH_S = 2.0
APPROACH_GROW = 1.3
STAND_TOP_PX = 8
SURE_SCORE = 0.5                # counted as a person (n) / chased only above this: a weak
                                # 0.25-0.4 false "person" by the couch was seen Dec 11 2026
people = {"on": False, "t": 0.0, "box": None, "approach": False, "standing_close": False,
          "who": None,               # who: player's name in play mode (set by greeter)
          "score": 0.0, "n": 0,      # biggest box's score; boxes scoring >= SURE_SCORE
          "obstacles": [],           # [(label, box)] every NON-person object (chase avoids)
          "boxes": [],               # every person box (the floor check ignores people)
          "floor": [], "floor_t": 0.0}   # floor_check.py: boxes of "not floor" in front
OBSTACLE_SCORE = 0.4


def faces(det, img):
    """-> ([(label, score, box)], {box: raw YuNet row}); the row (box + 5 landmarks) is
    what SFace's alignCrop needs."""
    _, found = det.detect(img)
    out, rows = [], {}
    for f in [] if found is None else found:
        x, y, w, h = (float(v) for v in f[:4])
        box = (int(x), int(y), int(x + w), int(y + h))
        out.append(("face", float(f[-1]), box))
        rows[box] = f
    return out, rows


def load_gallery():
    import glob
    import numpy as np
    return {os.path.splitext(os.path.basename(p))[0]: np.load(p)
            for p in sorted(glob.glob(os.path.join(FACES_DIR, "*.npy")))}


def identify(feat, gallery, rec):
    """(name or None, best cosine score) against every enrolled sample."""
    best, best_score = None, 0.0
    for name, feats in gallery.items():
        score = max(rec.match(feat, f.reshape(1, -1), cv2.FaceRecognizerSF_FR_COSINE)
                    for f in feats)
        if score > best_score:
            best, best_score = name, score
    return (best if best_score >= MATCH else None), best_score


def start_enroll(name, autosave=True):
    enroll.update(name=name.lower(), samples=[], last=0.0, done=None, ready=None,
                  autosave=autosave)


def cancel_enroll():
    enroll.update(name=None, samples=[], ready=None)


def save_samples(name, samples):
    """Save (or ADD to) NAME's samples in ~/faces/NAME.npy and reload the gallery."""
    import numpy as np
    os.makedirs(FACES_DIR, mode=0o700, exist_ok=True)
    os.chmod(FACES_DIR, 0o700)
    path = os.path.join(FACES_DIR, f"{name.lower()}.npy")
    arr = np.asarray(samples, dtype=np.float32)
    if os.path.isfile(path):
        arr = np.concatenate([np.load(path), arr])
    np.save(path, arr)
    reload["now"] = True
    return path


def _enroll_step(feat, w, now):
    import numpy as np
    if w < REC_MIN_W or now - enroll["last"] < ENROLL_GAP_S:
        return
    enroll["samples"].append(feat.flatten())
    enroll["last"] = now
    print(f"  sample {len(enroll['samples'])}/{ENROLL_SAMPLES}  (face {w} px)", flush=True)
    if len(enroll["samples"]) >= ENROLL_SAMPLES:
        arr = np.array(enroll["samples"], dtype=np.float32)
        if enroll["autosave"]:
            enroll["done"] = save_samples(enroll["name"], arr)
        else:
            enroll["ready"] = arr
        enroll.update(name=None, samples=[])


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


def persons(hailo, img, model_wh):
    """Person boxes (MAIN px) in a MAIN-size BGR(A) frame. LETTERBOXED to the model's
    square input, not squashed: Dec 11 2026 the squashed 16:9 -> 640x640 lores made a
    legs-only figure half as wide and it was often not found at all."""
    mw, mh = model_wh
    scale = min(mw / MAIN[0], mh / MAIN[1])
    w, h = int(MAIN[0] * scale), int(MAIN[1] * scale)
    top = (mh - h) // 2
    canvas = np.zeros((mh, mw, 3), dtype=np.uint8)
    canvas[top:top + h, :w] = cv2.resize(img[:, :, :3], (w, h), interpolation=cv2.INTER_AREA)
    out, obstacles = [], []
    for cls, dets in enumerate(hailo.run(canvas)):  # per class: [y0, x0, y1, x1, score]
        for d in dets:
            if d[4] < (PERSON_SCORE if cls == 0 else OBSTACLE_SCORE):
                continue
            y0, x0, y1, x1 = (float(v) for v in d[:4])
            box = (int(x0 * mw / scale), int((y0 * mh - top) / scale),
                   int(x1 * mw / scale), int((y1 * mh - top) / scale))
            box = tuple(max(0, min(v, lim)) for v, lim in zip(box, (MAIN[0], MAIN[1]) * 2))
            if cls == 0:
                out.append((float(d[4]), box))
            else:          # chair, couch, table, toys ... (Dec 11 2026: chased into things)
                obstacles.append((cam_detect.COCO[cls] if cls < len(cam_detect.COCO)
                                  else str(cls), box))
    people["obstacles"] = obstacles
    people["boxes"] = [b for _, b in out]
    return out


def feet_in(box):
    """Lens-to-feet distance in inches from a person box; 0 if the feet are at/under the
    bottom edge (very close), 999 if at/above the horizon (far, or unusable)."""
    row = box[3]
    if row >= MAIN[1] - 3:
        return 0.0
    if row <= FEET_V0 + 5:
        return 999.0
    return FEET_K / (row - FEET_V0)


def count_people(found):
    """Sure person boxes, with side-by-side boxes whose feet are on the same row merged:
    Dec 11 2026 one person close up was counted as 2 (each leg its own box) and asked
    "do you want to play too?". Two kids shoulder to shoulder count as one - acceptable."""
    boxes = sorted(b for sc, b in found if sc >= SURE_SCORE)
    groups = []
    for b in boxes:
        g = groups[-1] if groups else None
        ix = min(b[2], g[2]) - max(b[0], g[0]) if g else 0
        iy = min(b[3], g[3]) - max(b[1], g[1]) if g else 0
        small = min((b[2] - b[0]) * (b[3] - b[1]), (g[2] - g[0]) * (g[3] - g[1])) if g else 1
        if g and ((b[0] - g[2] < 0.3 * max(b[2] - b[0], g[2] - g[0])
                   and abs(b[3] - g[3]) < 0.1 * MAIN[1])
                  or (ix > 0 and iy > 0 and ix * iy > 0.3 * small)):   # one box inside
            # the other (a leg box within the body box: still "2 people" Dec 11 2026)
            groups[-1] = (min(g[0], b[0]), min(g[1], b[1]), max(g[2], b[2]), max(g[3], b[3]))
        else:
            groups.append(b)
    return len(groups)


def person_loop(hailo, cam, stop, model_wh):
    hist = []                                     # (t, area) of the biggest person box
    while not stop.is_set():
        img = cam.capture_array("main")
        now = time.time()
        found = persons(hailo, img, model_wh)
        box, score = None, 0.0
        if found:
            score, box = max(found, key=lambda f: (f[1][2] - f[1][0]) * (f[1][3] - f[1][1]))
            hist.append((now, (box[2] - box[0]) * (box[3] - box[1])))
            hist = [h for h in hist if now - h[0] <= APPROACH_S]
        else:
            hist = []
        approach = len(hist) >= 3 and hist[-1][1] >= APPROACH_GROW * min(a for _, a in hist)
        standing = box is not None and box[1] <= STAND_TOP_PX and box[3] - box[1] >= MAIN[1] / 2
        people.update(t=now, box=box, approach=approach, standing_close=standing,
                      score=score, n=count_people(found))
        time.sleep(PERSON_PERIOD)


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
    rec = cv2.FaceRecognizerSF.create(REC_MODEL, "") if os.path.isfile(REC_MODEL) else None
    gallery = load_gallery() if rec else {}
    filters = {0: StillFilter(), 1: StillFilter()}
    last = 0.0
    floor = None
    try:                                  # stereo floor check, if calibrated (floor_check.py)
        import floor_check
        if os.path.isfile(floor_check.H_FILE):
            floor = floor_check.FloorCheck()
            print("floor check ON", flush=True)
        else:
            print(f"floor check OFF (no {floor_check.H_FILE})", flush=True)
    except Exception as e:
        print(f"floor check OFF ({e})", flush=True)
    while not stop.is_set():
        if reload["now"]:
            reload["now"] = False
            gallery = load_gallery()
        dets, still, imgs, rows = {}, {}, {}, {}
        for i in (0, 1):
            imgs[i] = grab(cams[i])
            found, rows[i] = faces(det, imgs[i])
            dets[i], still[i] = filters[i].split(found, time.time())
        if floor is not None:             # the same pair of pictures: cheapest sync we have
            try:
                fb = floor.obstacles(imgs[0], imgs[1], exclude=list(people["boxes"]))
                people.update(floor=fb, floor_t=time.time())
            except Exception as e:
                print(f"floor check failed: {e}", flush=True)
                floor = None
        best, reason = check(dets, d0, len(still[0]) + len(still[1]))
        name, face_w = None, 0
        if best:
            z_in, li, ri = best
            lb, rb = dets[1][li][2], dets[0][ri][2]
            reason = f"dy {(lb[1] + lb[3]) / 2 - (rb[1] + rb[3]) / 2:+.0f}"   # signed offset
            face_w = rb[2] - rb[0]
            if rec and face_w >= REC_MIN_W and (gallery or enroll["name"]):
                feat = rec.feature(rec.alignCrop(imgs[REC_CAM], rows[REC_CAM][rb]))
                if enroll["name"]:
                    _enroll_step(feat, face_w, time.time())
                elif gallery:
                    name, score = identify(feat, gallery, rec)
                    reason += f", best match {score:.2f}"
            for side, idx in ((1, li), (0, ri)):
                _, s, box = dets[side][idx]
                dets[side][idx] = (f"HEAD {name + ' ' if name else ''}{z_in:.0f}in", s, box)
        state.update(head=best[0] if best else None, reason=reason, t=time.time(),
                     name=name, face_w=face_w)
        drawn = {i: dets[i] + [("still", s, b) for _, s, b in still[i]] for i in (0, 1)}
        if people["box"] and time.time() - people["t"] < 1.0:
            tag = (people["who"] or "") if people["who"] else (
                   "approaching" if people["approach"]
                   else "standing" if people["standing_close"] else "")
            drawn[0] = drawn[0] + [(f"person {tag}", 0, people["box"])]
        if time.time() - people["floor_t"] < 1.0:
            drawn[0] = drawn[0] + [("floor?", 0, b) for b in people["floor"]]
        cam_detect.detections.update(drawn)           # drawn on the stream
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
    hailo, model_wh = None, None
    try:
        from picamera2.devices import Hailo
        hailo = Hailo(PERSON_MODEL)
        mh, mw, _ = hailo.get_input_shape()
        model_wh = (mw, mh)
    except Exception as e:                       # faces still work without it
        print(f"person detection OFF (Hailo: {e})", flush=True)
        hailo = None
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
    workers = [threading.Thread(target=loop, args=(cams, d0, stop, quiet), daemon=True)]
    if hailo:
        workers.append(threading.Thread(target=person_loop, args=(hailo, cams[0], stop, model_wh),
                                        daemon=True))
        people["on"] = True
    for w in workers:
        w.start()
    return cams, stop, workers, hailo


def shutdown(handle):
    cams, stop, workers, hailo = handle
    stop.set()
    for w in workers:
        w.join(timeout=2)
    if hailo:
        hailo.close()
    for cam in cams:
        cam.stop_recording()
        cam.close()


def main():
    global MAX_IN
    args = sys.argv[1:]
    if args and args[0] == "list":
        g = load_gallery()
        print("\n".join(f"{n}: {len(f)} samples" for n, f in g.items()) or "nobody enrolled")
        return
    if args and args[0] == "enroll":
        if len(args) < 2 or not args[1].isalpha():
            sys.exit("usage: head_gate.py enroll NAME   (letters only)")
        if not os.path.isfile(REC_MODEL):
            sys.exit(f"missing model: {REC_MODEL}")
        MAX_IN = 120.0
        start_enroll(args[1])
        handle = start(quiet=True)
        print(f"ENROLL {args[1].lower()}: kneel ~3 ft in front of the robot, look at it, "
              f"turn your head a little. Nobody else in view. "
              f"Watch http://robot.local:{cam_detect.PORT}/", flush=True)
        threading.Thread(target=cam_detect.Server(("", cam_detect.PORT),
                                                  cam_detect.Handler).serve_forever,
                         daemon=True).start()
        try:
            while not enroll["done"]:
                time.sleep(0.2)
            print(f"\nENROLLED -> {enroll['done']}", flush=True)
        except KeyboardInterrupt:
            print("\nenroll cancelled, nothing saved", flush=True)
        finally:
            shutdown(handle)
        return
    if args:
        MAX_IN = float(args[0])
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
