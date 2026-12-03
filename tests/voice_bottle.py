#!/usr/bin/env python3
"""Voice-activated bottle run: say "bottle" and the robot drives to it; say "stop" to abort.

DRIVES ALL FOUR MOTORS (through approach_bottle.py). Floor, clear path, hand near the
battery T-plug. Run through the wrapper:

    bash tests/run.sh tests/voice_bottle.py [mic_device]      (default plughw:2,0)

Offline speech recognition with Vosk, restricted to the words "bottle" and "stop", so it
is fast and ignores everything else. Needs (once, on the Pi):
    .venv/bin/pip install vosk
    sudo apt install -y espeak-ng          (optional: spoken replies on the speaker)
    model in ~/models/vosk-model-small-en-us-0.15

Each "bottle" starts `approach_bottle.py 2` as a child process. "stop" (or Ctrl-C) sends
it SIGINT -> its finally turns the motors off. This parent never touches gpiozero, so it
can and does pull PWM pins 12/13/18/19 down after every child exits (gpiozero leaves them
floating), the same job run.sh does at the very end.
Mic = card 2, speaker = card 3 (see OPEN_ITEMS.md 2a).
"""
import json
import os
import shutil
import signal
import subprocess
import sys

from vosk import KaldiRecognizer, Model, SetLogLevel

MIC = sys.argv[1] if len(sys.argv) > 1 else "plughw:2,0"
SPEAKER = "plughw:3,0"
MODEL_DIR = os.path.expanduser("~/models/vosk-model-small-en-us-0.15")
RATE = 16000
CHUNK = 4000                     # bytes = 2000 samples = 0.125 s
PWM_PINS = (12, 13, 18, 19)
HERE = os.path.dirname(os.path.abspath(__file__))
APPROACH = [sys.executable, os.path.join(HERE, "approach_bottle.py"), "2"]


def pull_down():
    for p in PWM_PINS:
        subprocess.run(["pinctrl", "set", str(p), "ip", "pd"], check=False)


def say(text):
    print(f"[say] {text}", flush=True)
    if shutil.which("espeak-ng"):
        subprocess.run(f'espeak-ng --stdout "{text}" | aplay -q -D {SPEAKER}',
                       shell=True, check=False)


def stop_child(child):
    if child and child.poll() is None:
        child.send_signal(signal.SIGINT)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main():
    if not os.path.isdir(MODEL_DIR):
        sys.exit(f"Vosk model not found at {MODEL_DIR}")
    SetLogLevel(-1)
    rec = KaldiRecognizer(Model(MODEL_DIR), RATE, '["bottle", "stop", "[unk]"]')
    mic = subprocess.Popen(["arecord", "-q", "-D", MIC, "-f", "S16_LE", "-r", str(RATE),
                            "-c", "1", "-t", "raw"], stdout=subprocess.PIPE)
    child = None
    say("ready")
    rec.Reset()
    print('Listening: say "bottle" to go, "stop" to abort. Ctrl-C to quit.', flush=True)
    try:
        while True:
            data = mic.stdout.read(CHUNK)
            if not data:
                sys.exit("microphone stream ended - check the mic device")
            if rec.AcceptWaveform(data):
                words = json.loads(rec.Result()).get("text", "").split()
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "").split()
                words = ["stop"] if "stop" in partial else []   # act on "stop" early
                if words:
                    rec.Reset()
            if words:
                print(f"heard: {' '.join(words)}", flush=True)

            if child and child.poll() is not None:
                print(f"--- run finished (exit {child.returncode}) ---", flush=True)
                child = None
                pull_down()
                say("done")
                rec.Reset()

            if "stop" in words and child:
                print("STOP by voice", flush=True)
                stop_child(child)
            elif "bottle" in words and not child:
                say("on my way")    # never say a keyword: the mic hears the speaker
                rec.Reset()
                pull_down()
                child = subprocess.Popen(APPROACH)
    except KeyboardInterrupt:
        pass
    finally:
        stop_child(child)
        pull_down()
        mic.terminate()


if __name__ == "__main__":
    main()
