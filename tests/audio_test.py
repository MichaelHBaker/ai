#!/usr/bin/env python3
"""Audio test: record 5 s from the USB mic, play it back on the USB speaker.

No GPIO, no motor power needed. Find card numbers first:
    arecord -l      (mic)        aplay -l      (speaker)

    python3 tests/audio_test.py [mic_card] [speaker_card]     (defaults 2 and 3)

Card numbers can change between boots or USB ports - if it fails, re-check with -l.
"""
import subprocess
import sys

mic = sys.argv[1] if len(sys.argv) > 1 else "2"
spk = sys.argv[2] if len(sys.argv) > 2 else "3"
WAV = "/tmp/audio_test.wav"

input(f"Mic plughw:{mic},0 -> speaker plughw:{spk},0. Press Enter, then speak for 5 s...")
print("Recording 5s...")
subprocess.run(["arecord", "-D", f"plughw:{mic},0", "-d", "5", "-f", "cd", "-t", "wav", WAV],
               check=True)
print("Playing back...")
subprocess.run(["aplay", "-D", f"plughw:{spk},0", WAV], check=True)
print("Done. Pass = you heard your recording clearly.")
