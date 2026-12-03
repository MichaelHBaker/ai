#!/usr/bin/env python3
"""Live stream of BOTH cameras side by side over HTTP (MJPEG) - view in any browser.

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/cam_stream.py [port]        (default 8000)

Then open  http://robot.local:8000/  (Ctrl-C on the Pi to stop).
Each camera also has its own stream: /cam0.mjpg and /cam1.mjpg.
Camera 0 = robot RIGHT, camera 1 = robot LEFT (confirmed by the owner Dec 3 2026).
Both are mounted upside down; the 180 rotation below corrects it.
"""
import io
import socketserver
import sys
from http import server
from threading import Condition

from libcamera import Transform
from picamera2 import Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
SIZE = (960, 540)      # per camera; two streams at once, keep it modest

PAGE = b"""<html><head><title>robot cams</title></head>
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


outputs = {}   # "/cam0.mjpg" -> StreamingOutput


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
                pass  # viewer closed the page
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass  # keep the console quiet


class Server(socketserver.ThreadingMixIn, server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


cams = []
for i in (0, 1):
    cam = Picamera2(i)
    # Both cameras are mounted upside down on the camera bar: rotate 180 in the ISP.
    cam.configure(cam.create_video_configuration(main={"size": SIZE},
                                                 transform=Transform(hflip=1, vflip=1)))
    out = StreamingOutput()
    cam.start_recording(MJPEGEncoder(), FileOutput(out))
    outputs[f"/cam{i}.mjpg"] = out
    cams.append(cam)

print(f"Both cameras streaming at http://robot.local:{PORT}/  (Ctrl-C to stop)")
try:
    Server(("", PORT), Handler).serve_forever()
except KeyboardInterrupt:
    pass
finally:
    for cam in cams:
        cam.stop_recording()
