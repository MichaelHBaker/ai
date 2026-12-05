#!/usr/bin/env python3
"""Head gate: is someone's face in the binocular view, close to the robot?

Touches no motor GPIO and does not use the Hailo. Run through the wrapper:

    bash tests/run.sh tests/head_gate.py [MAX_IN]        (default 40 in)

Prints one line per check (every PERIOD s):
    HEAD 23.5        a face is in both cameras, 23.5 in from the lenses
    NOHEAD ...       nobody qualifies, with the reason
voice_bottle.py runs this as a child process and reads those lines. Stream with the face
boxes at http://robot.local:8000/ ("HEAD 24in" on the one that qualifies).

Face DETECTION only (no recognition, nothing stored): OpenCV YuNet on the CPU, on each
camera's 640x360 low-res stream. A HEAD is a face matched in BOTH cameras
(stereo_range.match: similar height, not cut off by the left/right edge) whose stereo range
is <= MAX_IN. Eyes/nose/mouth must be visible, so legs never count.

History: Dec 5 2026 v1 used Hailo "person" boxes and required the top of the box inside the
frame to tell a head from legs. It never passed: the cameras sit ~4 in off the floor, so at
35 in the frame top is only ~27 in up and a kneeling person's head is above it (box top at
y=0 in every reading, 33-70 in). The Hailo-10H has no face model on this card (scrfd and
personface are Hailo-8L only), hence YuNet on the CPU.

Model (once):  ~/models/face/face_detection_yunet_2023mar.onnx  (OpenCV >= 4.8)
Camera 0 = robot RIGHT, camera 1 = robot LEFT; both mounted upside down.
"""
import os
import sys
import threading
import time

import cv2
from libcamera import Transform
from picamera2 import Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

import cam_detect   # MJPEG server, box drawing, detections dict
import stereo_range

DET_MODEL = os.path.expanduser("~/models/face/face_detection_yunet_2023mar.onnx")
MAX_IN = float(sys.argv[1]) if len(sys.argv) > 1 else 40.0
MAIN = cam_detect.SIZE          # 1280x720: stereo calibration is in these pixels
LORES = (640, 360)
SCALE = MAIN[0] / LORES[0]
DET_SCORE = 0.7
PERIOD = 0.5


def faces(det, img):
    _, found = det.detect(img)
    out = []
    for f in [] if found is None else found:
        x, y, w, h = (float(v) * SCALE for v in f[:4])
        out.append(("face", float(f[-1]), (int(x), int(y), int(x + w), int(y + h))))
    return out


def check(dets, d0):
    """Return (z_in, li, ri) for the nearest qualifying face, else (None, reason)."""
    best, why = None, []
    for _, li, ri, disp, _ in stereo_range.match(dets):
        z_in = stereo_range.distance(disp, d0) / 0.0254
        if z_in > MAX_IN:
            why.append(f"too far {z_in:.0f}in")
        elif best is None or z_in < best[0]:
            best = (z_in, li, ri)
    if best:
        return best, None
    n_l, n_r = len(dets[1]), len(dets[0])
    reason = "; ".join(why) or ("no face matched in both cameras" if n_l or n_r
                                else "no face seen")
    return None, f"faces L{n_l} R{n_r}: {reason}"


def loop(cams, d0, stop):
    det = cv2.FaceDetectorYN.create(DET_MODEL, "", LORES, DET_SCORE)
    last = 0.0
    while not stop.is_set():
        dets = {i: faces(det, cams[i].capture_array("lores")) for i in (0, 1)}
        best, reason = check(dets, d0)
        if best:
            z_in, li, ri = best
            for side, idx in ((1, li), (0, ri)):
                _, s, box = dets[side][idx]
                dets[side][idx] = (f"HEAD {z_in:.0f}in", s, box)
        cam_detect.detections.update(dets)          # drawn on the stream
        if time.time() - last >= PERIOD:
            last = time.time()
            print(f"HEAD {best[0]:.1f}" if best else f"NOHEAD  {reason}", flush=True)


def main():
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
            lores={"size": LORES, "format": "RGB888"},      # BGR byte order, as OpenCV wants
            transform=Transform(hflip=1, vflip=1)))
        cam.pre_callback = cam_detect.make_drawer(i)
        out = cam_detect.StreamingOutput()
        cam.start_recording(MJPEGEncoder(), FileOutput(out))
        cam_detect.outputs[f"/cam{i}.mjpg"] = out
        cams.append(cam)

    stop = threading.Event()
    worker = threading.Thread(target=loop, args=(cams, d0, stop), daemon=True)
    worker.start()
    print(f"Head gate: face in both cameras, <= {MAX_IN:.0f} in. "
          f"Stream at http://robot.local:{cam_detect.PORT}/ (Ctrl-C to stop)", flush=True)
    try:
        cam_detect.Server(("", cam_detect.PORT), cam_detect.Handler).serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join(timeout=2)
        for cam in cams:
            cam.stop_recording()


if __name__ == "__main__":
    main()
