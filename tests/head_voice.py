#!/usr/bin/env python3
"""Say "see me" and the robot answers out loud: "yes, 24 inches" or
"no" with the reason. For trying the head gate at different distances without a screen.

Touches no motor GPIO, does not use the Hailo. Run through the wrapper:

    bash tests/run.sh tests/head_voice.py [MAX_IN]       (default 300 in = 25 ft)

Stream with the face boxes still at http://robot.local:8000/. Ctrl-C to quit.
Uses head_gate.py (YuNet faces in both cameras + stereo range) and the mic/speaker/Vosk
setup from voice_bottle.py (devices found by name). Replies never contain "see me", so
the mic hearing the speaker cannot re-trigger the question.
"""
import json
import re
import subprocess
import sys
import threading
import time

from vosk import KaldiRecognizer, Model, SetLogLevel

import cam_detect
import head_gate
import voice_bottle as vb

QUESTION = "see me"
STALE_S = 1.5        # a detection result older than this counts as "not looking"


def answer():
    s = head_gate.state
    if time.time() - s["t"] > STALE_S:
        return "sorry, my cameras are not running"
    if s["head"] is not None:
        z = s["head"]
        return f"yes, {z:.0f} inches" if z < 60 else f"yes, {z / 12:.0f} feet"
    reason = s["reason"]
    m = re.search(r"too far (\d+)in", reason)
    if m:
        return f"no, you are {m.group(1)} inches away. come closer"
    if "too far" in reason:
        return "no, I only see faces far away"
    if "biggest" in reason:       # a face in each camera, but they did not pair up
        return "no, my two cameras do not agree on your face"
    if "only still faces" in reason:
        return "no, I only see pictures. wave or move a little"
    if "no face matched" in reason:
        return "no, only one camera sees a face. move to the middle"
    return "no, I do not see a face"


def main():
    head_gate.MAX_IN = float(sys.argv[1]) if len(sys.argv) > 1 else 300.0
    print(f"mic: {vb.MIC or 'NOT FOUND'}   speaker: {vb.SPEAKER or 'NOT FOUND'}", flush=True)
    if vb.MIC is None:
        sys.exit("microphone not found - check `arecord -l`")
    vb.start_keep_awake()
    handle = head_gate.start(quiet=True)
    server = cam_detect.Server(("", cam_detect.PORT), cam_detect.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    SetLogLevel(-1)
    rec = KaldiRecognizer(Model(vb.MODEL_DIR), vb.RATE, json.dumps([QUESTION, "[unk]"]))
    mic = subprocess.Popen(["arecord", "-q", "-D", vb.MIC, "-f", "S16_LE", "-r",
                            str(vb.RATE), "-c", "1", "-t", "raw"], stdout=subprocess.PIPE)
    vb.say("ready")
    rec.Reset()
    print(f'Say: "{QUESTION}"  (max {head_gate.MAX_IN:.0f} in; stream at '
          f"http://robot.local:{cam_detect.PORT}/; Ctrl-C to quit)", flush=True)
    try:
        while True:
            data = mic.stdout.read(vb.CHUNK)
            if not data:
                sys.exit("microphone stream ended - check the mic device")
            if not rec.AcceptWaveform(data):
                continue
            text = json.loads(rec.Result()).get("text", "")
            if QUESTION not in text:
                continue
            s = head_gate.state
            print(f"heard: {text}   -> head={s['head']}  ({s['reason']})", flush=True)
            vb.say(answer())
            rec.Reset()
    except KeyboardInterrupt:
        pass
    finally:
        mic.terminate()
        server.shutdown()
        head_gate.shutdown(handle)


if __name__ == "__main__":
    main()
