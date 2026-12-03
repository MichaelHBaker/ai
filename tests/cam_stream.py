#!/usr/bin/env python3
"""Live camera stream over HTTP (MJPEG) - view it in any browser on the LAN.

Touches no motor GPIO, safe with everything plugged in. Run through the wrapper:

    bash tests/run.sh tests/cam_stream.py [camera] [port]     (defaults: 0, 8000)

Then open  http://robot.local:8000/  (Ctrl-C on the Pi to stop).
camera 0 / 1 = the two imx708_wide (order as listed by rpicam-hello --list-cameras).
"""
import io
import socketserver
import sys
from http import server
from threading import Condition

from picamera2 import Picamera2
from picamera2.encoders import MJPEGEncoder
from picamera2.outputs import FileOutput

CAM = int(sys.argv[1]) if len(sys.argv) > 1 else 0
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
SIZE = (1280, 720)

PAGE = f"""<html><head><title>robot cam {CAM}</title></head>
<body style="margin:0;background:#111">
<img src="/stream.mjpg" style="width:100%;height:auto"/>
</body></html>""".encode()


class StreamingOutput(io.BufferedIOBase):
    def __init__(self):
        self.frame = None
        self.condition = Condition()

    def write(self, buf):
        with self.condition:
            self.frame = buf
            self.condition.notify_all()


class Handler(server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)
        elif self.path == "/stream.mjpg":
            self.send_response(200)
            self.send_header("Cache-Control", "no-cache, private")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=FRAME")
            self.end_headers()
            try:
                while True:
                    with output.condition:
                        output.condition.wait()
                        frame = output.frame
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


picam2 = Picamera2(CAM)
picam2.configure(picam2.create_video_configuration(main={"size": SIZE}))
output = StreamingOutput()
picam2.start_recording(MJPEGEncoder(), FileOutput(output))
print(f"Camera {CAM} streaming at http://robot.local:{PORT}/  (Ctrl-C to stop)")
try:
    Server(("", PORT), Handler).serve_forever()
except KeyboardInterrupt:
    pass
finally:
    picam2.stop_recording()
