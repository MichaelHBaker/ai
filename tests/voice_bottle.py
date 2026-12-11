#!/usr/bin/env python3
"""Voice-activated bottle run: say "bottle" and the robot drives to it; say "stop" to abort.

DRIVES ALL FOUR MOTORS (through approach_bottle.py). Floor, clear path, hand near the
battery T-plug. Run through the wrapper:

    bash tests/run.sh tests/voice_bottle.py

Offline speech recognition with Vosk, restricted to the words "bottle" and "stop", so it
is fast and ignores everything else. Needs (once, on the Pi):
    .venv/bin/pip install vosk
    sudo apt install -y espeak-ng          (optional: spoken replies on the speaker)
    model in ~/models/vosk-model-small-en-us-0.15

Each "bottle" starts `approach_bottle.py 2` as a child process. "stop" (or Ctrl-C) sends
it SIGINT -> its finally turns the motors off. This parent never touches gpiozero, so it
can and does pull PWM pins 12/13/18/19 down after every child exits (gpiozero leaves them
floating), the same job run.sh does at the very end.
Mic and speaker are found by NAME, not card number: the numbers change when a USB device
re-enumerates (Dec 3 2026: power-cycling the speaker moved it from card 3 to card 2).
  mic     = "USB PnP Sound Device"  (arecord -l)
  speaker = "USB2.0 Device"         (aplay -l; it also lists a capture device - not used)
"""
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

from vosk import KaldiRecognizer, Model, SetLogLevel

MIC_NAME = "USB PnP Sound Device"
SPEAKER_NAME = "USB2.0 Device"
MODEL_DIR = os.path.expanduser("~/models/vosk-model-small-en-us-0.15")
STOP_WORDS = ("stop", "halt", "freeze")   # any one aborts; Dec 3 2026: a single "stop"
                                          # was missed once over motor noise
RATE = 16000
CHUNK = 4000                     # bytes = 2000 samples = 0.125 s
PWM_PINS = (12, 13, 18, 19)
HERE = os.path.dirname(os.path.abspath(__file__))
APPROACH = [sys.executable, os.path.join(HERE, "approach_bottle.py"), "2"]


def find_card(tool, name):
    """ALSA device string for the card whose [description] matches name, else None."""
    out = subprocess.run([tool, "-l"], capture_output=True, text=True).stdout
    for m in re.finditer(r"^card (\d+): \S+ \[(.*?)\]", out, re.M):
        if m.group(2) == name:
            return f"plughw:{m.group(1)},0"
    return None


MIC = find_card("arecord", MIC_NAME)
SPEAKER = find_card("aplay", SPEAKER_NAME)


def pull_down():
    for p in PWM_PINS:
        subprocess.run(["pinctrl", "set", str(p), "ip", "pd"], check=False)


SPEECH_WPM = 130                  # espeak default 175 is too fast for small children
                                  # (owner, Dec 11 2026: "say it slowly")
SPEAKER_LOCK = threading.Lock()   # say() and keep_awake() must not open the device at once
KEEP_AWAKE_S = 60                 # the speaker switches itself off after a few silent minutes
                                  # and then needs its button pressed (Dec 5 2026)
_HUM = bytes(b for i in range(4800)                      # 0.3 s of 50 Hz at ~-50 dBFS:
             for b in int(100 * math.sin(2 * 3.14159 * 50 * i / 16000))
             .to_bytes(2, "little", signed=True))         # inaudible, but not digital silence


def speaker():
    """Re-find the speaker every time: it re-enumerates with a new card number when it
    wakes or is power-cycled (card 3 -> 2 -> 3 on Dec 3-5 2026)."""
    global SPEAKER
    SPEAKER = find_card("aplay", SPEAKER_NAME)
    return SPEAKER


def say(text, wpm=None, gap=None):
    """Speak text. wpm: words per minute (default SPEECH_WPM); gap: extra pause between
    words in 10 ms units (espeak -g), for instructions a small child must repeat."""
    print(f"[say] {text}", flush=True)
    with SPEAKER_LOCK:
        dev = speaker()
        if dev and shutil.which("espeak-ng"):
            subprocess.run(f'espeak-ng -s {wpm or SPEECH_WPM} -g {gap or 0} --stdout "{text}" '
                           f'| aplay -q -D {dev}',
                           shell=True, check=False)
        elif not dev:
            print("  (speaker NOT FOUND - press its button)", flush=True)


def keep_awake():
    """Background thread: play a near-silent hum every KEEP_AWAKE_S so the speaker's
    idle timer never runs out. Started by start_keep_awake()."""
    while True:
        time.sleep(KEEP_AWAKE_S)
        with SPEAKER_LOCK:
            dev = speaker()
            if dev:
                subprocess.run(["aplay", "-q", "-D", dev, "-f", "S16_LE", "-r", "16000",
                                "-c", "1", "-t", "raw"], input=_HUM, check=False)


def start_keep_awake():
    threading.Thread(target=keep_awake, daemon=True).start()


def stop_child(child):
    if child and child.poll() is None:
        child.send_signal(signal.SIGINT)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main():
    print(f"mic: {MIC or 'NOT FOUND'} ({MIC_NAME})   speaker: {SPEAKER or 'NOT FOUND'} "
          f"({SPEAKER_NAME})", flush=True)
    if MIC is None:
        sys.exit("microphone not found - check `arecord -l`")
    start_keep_awake()
    if not os.path.isdir(MODEL_DIR):
        sys.exit(f"Vosk model not found at {MODEL_DIR}")
    SetLogLevel(-1)
    grammar = json.dumps(["bottle", *STOP_WORDS, "[unk]"])
    rec = KaldiRecognizer(Model(MODEL_DIR), RATE, grammar)
    mic = subprocess.Popen(["arecord", "-q", "-D", MIC, "-f", "S16_LE", "-r", str(RATE),
                            "-c", "1", "-t", "raw"], stdout=subprocess.PIPE)
    child = None
    say("ready")
    rec.Reset()
    print(f'Listening: say "bottle" to go, any of {STOP_WORDS} to abort. Ctrl-C to quit.',
          flush=True)
    try:
        while True:
            data = mic.stdout.read(CHUNK)
            if not data:
                sys.exit("microphone stream ended - check the mic device")
            if rec.AcceptWaveform(data):
                words = json.loads(rec.Result()).get("text", "").split()
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "").split()
                words = ["stop"] if set(partial) & set(STOP_WORDS) else []  # act early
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

            if set(words) & set(STOP_WORDS) and child:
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
