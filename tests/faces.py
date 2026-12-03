#!/usr/bin/env python3
"""Face enrollment and recognition on the LEFT camera (CPU: OpenCV YuNet + SFace).

Touches no motor GPIO. Run through the wrapper; watch at http://robot.local:8000/

    bash tests/run.sh tests/faces.py enroll NAME     collect 20 face samples, save, exit
    bash tests/run.sh tests/faces.py watch           label every face: name or "unknown"
    bash tests/run.sh tests/faces.py list            who is enrolled

People get down to camera level (the cameras sit ~4 in off the floor; a standing adult's
face is out of frame until ~90 in away). Enroll at 2-4 ft, face the robot, and turn your
head a little left/right/up/down while it collects so the samples vary.

Face data is biometric: it is kept in ~/faces on the Pi only (mode 700), never in git.
Enroll only people who have agreed. Delete someone with: rm ~/faces/NAME.npy

Models (download once, see OPEN_ITEMS.md):
  ~/models/face/face_detection_yunet_2023mar.onnx
  ~/models/face/face_recognition_sface_2021dec.onnx
Match: cosine similarity of 128-d SFace features, best over a person's samples;
>= MATCH (0.363, OpenCV's recommended cosine threshold) counts as that person.
"""
import _thread
import glob
import os
import sys
import threading
import time

import cv2
import numpy as np
from libcamera import Transform
from picamera2 import MappedArray, Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

import cam_detect   # reuse the MJPEG streaming server

MODELS = os.path.expanduser("~/models/face")
DET_MODEL = os.path.join(MODELS, "face_detection_yunet_2023mar.onnx")
REC_MODEL = os.path.join(MODELS, "face_recognition_sface_2021dec.onnx")
FACES_DIR = os.path.expanduser("~/faces")
CAM = 1                 # robot LEFT camera
MAIN = (1280, 720)
LORES = (640, 360)      # detection + recognition run on this (BGR) stream
SCALE = MAIN[0] / LORES[0]
DET_SCORE = 0.8
MATCH = 0.363
ENROLL_SAMPLES = 20
ENROLL_GAP_S = 0.4
MIN_FACE_PX = 50        # lores px; smaller faces are too blurry to enroll

PAGE = b"""<html><head><title>robot faces</title></head>
<body style="margin:0;background:#111;color:#ccc;font-family:sans-serif">
<div>cam 1 - LEFT - faces</div><img src="/cam1.mjpg" style="width:100%"/>
</body></html>"""

shown = []              # [(label, (x0, y0, x1, y1) in MAIN px, colour)]


def load_gallery():
    gallery = {}
    for path in sorted(glob.glob(os.path.join(FACES_DIR, "*.npy"))):
        gallery[os.path.splitext(os.path.basename(path))[0]] = np.load(path)
    return gallery


def identify(feat, gallery, rec):
    best, best_score = "unknown", 0.0
    for name, feats in gallery.items():
        score = max(rec.match(feat, f.reshape(1, -1), cv2.FaceRecognizerSF_FR_COSINE)
                    for f in feats)
        if score > best_score:
            best, best_score = name, score
    return (best if best_score >= MATCH else "unknown"), best_score


def draw(request):
    with MappedArray(request, "main") as m:
        for label, (x0, y0, x1, y1), colour in shown:
            cv2.rectangle(m.array, (x0, y0), (x1, y1), colour, 3)
            cv2.putText(m.array, label, (x0 + 4, max(y0 - 8, 20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, colour, 2)


def main_box(face):
    x, y, w, h = face[:4]
    return tuple(int(v * SCALE) for v in (x, y, x + w, y + h))


def worker(cam, mode, name, stop):
    global shown
    det = cv2.FaceDetectorYN.create(DET_MODEL, "", LORES, DET_SCORE)
    rec = cv2.FaceRecognizerSF.create(REC_MODEL, "")
    gallery = load_gallery() if mode == "watch" else {}
    samples, last_sample, last_print = [], 0.0, ""
    while not stop.is_set():
        img = cam.capture_array("lores")
        _, faces = det.detect(img)
        faces = [] if faces is None else list(faces)
        out = []
        if mode == "enroll":
            ok = len(faces) == 1 and faces[0][2] >= MIN_FACE_PX
            for f in faces:
                out.append((f"{name}? {len(samples)}/{ENROLL_SAMPLES}", main_box(f),
                            (0, 200, 255, 0) if ok else (0, 0, 255, 0)))
            if ok and time.time() - last_sample >= ENROLL_GAP_S:
                feat = rec.feature(rec.alignCrop(img, faces[0]))
                samples.append(feat.flatten())
                last_sample = time.time()
                print(f"  sample {len(samples)}/{ENROLL_SAMPLES}  (face {faces[0][2]:.0f} px)",
                      flush=True)
                if len(samples) >= ENROLL_SAMPLES:
                    os.makedirs(FACES_DIR, mode=0o700, exist_ok=True)
                    os.chmod(FACES_DIR, 0o700)
                    path = os.path.join(FACES_DIR, f"{name}.npy")
                    np.save(path, np.array(samples, dtype=np.float32))
                    print(f"\nENROLLED {name}: {len(samples)} samples -> {path}", flush=True)
                    shown = out
                    _thread.interrupt_main()
                    return
            elif len(faces) > 1:
                line = "  more than one face - only the person enrolling, please"
                if line != last_print:
                    print(line, flush=True)
                    last_print = line
        else:
            labels = []
            for f in faces:
                who, score = identify(rec.feature(rec.alignCrop(img, f)), gallery, rec)
                colour = (0, 255, 0, 0) if who != "unknown" else (0, 0, 255, 0)
                out.append((f"{who} {score:.2f}", main_box(f), colour))
                labels.append(f"{who} ({score:.2f}, {f[2]:.0f}px)")
            names = ", ".join(sorted(lb.split(" (")[0] for lb in labels)) or "(no face)"
            if names != last_print:          # print only when who-is-there changes
                print(", ".join(labels) or "(no face)", flush=True)
                last_print = names
        shown = out


def main():
    args = sys.argv[1:]
    mode = args[0] if args else "watch"
    if mode == "list":
        g = load_gallery()
        print("\n".join(f"{n}: {len(f)} samples" for n, f in g.items()) or "nobody enrolled")
        return
    if mode not in ("enroll", "watch") or (mode == "enroll" and len(args) < 2):
        sys.exit(__doc__)
    name = args[1].lower() if mode == "enroll" else None
    for path in (DET_MODEL, REC_MODEL):
        if not os.path.isfile(path):
            sys.exit(f"missing model: {path}")
    if mode == "watch" and not load_gallery():
        print("nobody enrolled yet - every face will show as unknown")

    cam = Picamera2(CAM)
    cam.configure(cam.create_video_configuration(
        main={"size": MAIN, "format": "XRGB8888"},
        lores={"size": LORES, "format": "RGB888"},
        transform=Transform(hflip=1, vflip=1)))     # cameras mounted upside down
    cam.pre_callback = draw
    out = cam_detect.StreamingOutput()
    cam.start_recording(MJPEGEncoder(), FileOutput(out))
    cam_detect.outputs["/cam1.mjpg"] = out
    cam_detect.PAGE = PAGE

    stop = threading.Event()
    threading.Thread(target=worker, args=(cam, mode, name, stop), daemon=True).start()
    if mode == "enroll":
        print(f"ENROLL {name}: get down to camera level 2-4 ft away, face the robot, "
              f"move your head slightly. Watch http://robot.local:{cam_detect.PORT}/")
    else:
        print(f"WATCH: faces labelled at http://robot.local:{cam_detect.PORT}/ (Ctrl-C to stop)")
    try:
        cam_detect.Server(("", cam_detect.PORT), cam_detect.Handler).serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        time.sleep(0.2)
        cam.stop_recording()


if __name__ == "__main__":
    main()
