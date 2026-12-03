#!/usr/bin/env python3
"""Both cameras side by side with Hailo-10H object detection boxes, streamed over HTTP.

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/cam_detect.py [model.hef] [threshold]

Defaults: /usr/share/hailo-models/yolov8m_h10.hef, 0.5. Open http://robot.local:8000/
(Ctrl-C on the Pi to stop). Other Hailo-10H detection model on the card: yolov11m_h10.hef.

Camera 0 = robot RIGHT, camera 1 = robot LEFT; both mounted upside down (rotated 180 here).
One Hailo device, one inference thread: it alternates between the two cameras' low-res
streams, and each camera's pre_callback draws the latest boxes onto its full-res frame
before the MJPEG encoder sees it.
"""
import io
import socketserver
import sys
import threading
import time
from http import server
from threading import Condition

import cv2
from libcamera import Transform
from picamera2 import MappedArray, Picamera2
from picamera2.devices import Hailo
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

DEFAULT_MODEL = "/usr/share/hailo-models/yolov8m_h10.hef"
THRESH = 0.5         # set by run()
PORT = 8000
SIZE = (1280, 720)   # main must be >= the 640x640 lores (model input) in both dimensions

COCO = ["person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
        "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
        "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
        "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis",
        "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard",
        "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork", "knife",
        "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli", "carrot",
        "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant", "bed",
        "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
        "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
        "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"]

PAGE = b"""<html><head><title>robot detect</title></head>
<body style="margin:0;background:#111;color:#ccc;font-family:sans-serif">
<div style="display:flex;gap:4px">
  <div style="flex:1"><div>cam 1 - LEFT</div><img src="/cam1.mjpg" style="width:100%"/></div>
  <div style="flex:1"><div>cam 0 - RIGHT</div><img src="/cam0.mjpg" style="width:100%"/></div>
</div>
</body></html>"""


class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()


outputs = {}                      # "/cam0.mjpg" -> StreamingOutput
detections = {0: [], 1: []}       # cam index -> [(label, score, (x0, y0, x1, y1)), ...]
capture_t = {0: 0.0, 1: 0.0}      # cam index -> time.time() when its last frame was grabbed


class Handler(server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)
        elif self.path in outputs:
            out = outputs[self.path]
            self.send_response(200)
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
            self.end_headers()
            try:
                while True:
                    with out.condition:
                        out.condition.wait()
                        frame = out.frame
                    self.wfile.write(b"--FRAME\r\n")
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(frame)))
                    self.end_headers()
                    self.wfile.write(frame)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass


class Server(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def extract(results, w, h):
    """Hailo NMS output: one array per class of [y0, x0, y1, x1, score], normalised."""
    found = []
    for cls, boxes in enumerate(results):
        for d in boxes:
            if d[4] >= THRESH:
                y0, x0, y1, x1 = d[:4]
                found.append((COCO[cls] if cls < len(COCO) else str(cls), float(d[4]),
                              (int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))))
    return found


def make_drawer(idx):
    def draw(request):
        with MappedArray(request, "main") as m:
            for label, score, (x0, y0, x1, y1) in detections[idx]:
                cv2.rectangle(m.array, (x0, y0), (x1, y1), (0, 255, 0, 0), 2)
                cv2.putText(m.array, f"{label} {score:.2f}", (x0 + 4, max(y0 - 6, 14)),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0, 0), 2)
    return draw


def print_summary(dets):
    summary = {("R", "L")[i]: sorted(d[0] for d in dets[i]) for i in (0, 1)}
    print(f"L {summary['L']}  |  R {summary['R']}", flush=True)


def infer_loop(hailo, cams, stop, report, period):
    last = 0
    while not stop.is_set():
        for idx, cam in enumerate(cams):
            frame = cam.capture_array("lores")
            capture_t[idx] = time.time()
            detections[idx] = extract(hailo.run(frame), *SIZE)
        if time.time() - last > period:
            last = time.time()
            report(detections)


def run(model=DEFAULT_MODEL, thresh=0.5, report=print_summary, period=2.0):
    """Stream both cameras with detection. report(detections) is called every `period` s
    from the inference thread; detections = {0: right cam list, 1: left cam list}.
    It may rewrite labels in place (they are drawn on the stream). Returns on Ctrl-C or
    when report calls _thread.interrupt_main()."""
    global THRESH
    THRESH = thresh
    with Hailo(model) as hailo:
        model_h, model_w, _ = hailo.get_input_shape()
        print(f"Model {model}: input {model_w}x{model_h}, threshold {thresh}")
        cams = []
        for i in (0, 1):
            cam = Picamera2(i)
            cfg = cam.create_video_configuration(
                main={"size": SIZE, "format": "XRGB8888"},
                lores={"size": (model_w, model_h), "format": "RGB888"},
                transform=Transform(hflip=1, vflip=1),
                controls={"FrameRate": 30})
            cam.configure(cfg)
            cam.pre_callback = make_drawer(i)
            out = StreamingOutput()
            cam.start_recording(MJPEGEncoder(), FileOutput(out))
            outputs[f"/cam{i}.mjpg"] = out
            cams.append(cam)

        stop = threading.Event()
        worker = threading.Thread(target=infer_loop, args=(hailo, cams, stop, report, period),
                                  daemon=True)
        worker.start()
        print(f"Streaming with detection at http://robot.local:{PORT}/  (Ctrl-C to stop)")
        try:
            Server(("", PORT), Handler).serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            worker.join(timeout=2)
            for cam in cams:
                cam.stop_recording()


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_MODEL,
        float(sys.argv[2]) if len(sys.argv) > 2 else 0.5)
