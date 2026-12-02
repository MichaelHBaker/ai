#!/usr/bin/env python3
"""Hand-spin encoder check - touches no motor GPIO, safe with everything plugged in.

Decodes A/B quadrature on all four encoders with gpiozero's RotaryEncoder, so the
count is signed (direction) and correct at any hand speed. Turn ONE wheel at a time.

    bash tests/run.sh tests/enc_check.py        (Ctrl-C to stop)

Each field: wheel, live A/B levels, signed steps.
- steps: one per full quadrature cycle = 800 per wheel turn (same as encoder_rev_test).
- Left wheels have A/B swapped in software (the left-side mirror; never swap wires),
  so turning ANY wheel FORWARD should move its steps the same way on all four.
- Diagnosis: a level that flips while steps stay 0 means the OTHER channel is missing.
"""
import time
from gpiozero import RotaryEncoder

# Pins per Sensor_Wiring_Reference.xlsx / SCAD MASTER PIN TABLE (BCM): (yellow A, white B).
# Left side listed as (B, A): the software mirror from CLAUDE.md.
ENCODERS = {
    "LF": (21, 20),   # mtr_l_f  A=GPIO20 pin 38, B=GPIO21 pin 40 (swapped: mirror)
    "RF": (5, 6),     # mtr_r_f  A=GPIO5  pin 29, B=GPIO6  pin 31
    "LR": (26, 16),   # mtr_l_b  A=GPIO16 pin 36, B=GPIO26 pin 37 (swapped: mirror)
    "RR": (25, 22),   # mtr_r_b  A=GPIO25 pin 22, B=GPIO22 pin 15
}

# Measured Dec 2 2026: with this mapping (left side A/B swapped) a FORWARD hand turn gives
# NEGATIVE raw RotaryEncoder steps on all four wheels (RF -360, RR -368, LF -288, LR -330
# for ~half turns; turning back returned each to near 0). So forward = -raw. Drive code
# should use the same pin order and sign.
FORWARD_SIGN = -1

rotors = {name: RotaryEncoder(a, b, max_steps=0) for name, (a, b) in ENCODERS.items()}


def status():
    return " | ".join(
        f"{n} {int(r.a.value)}{int(r.b.value)} {FORWARD_SIGN * r.steps:+d}"
        for n, r in rotors.items())


print("Turn one wheel at a time by hand. Ctrl-C to stop.")
print("Each field: wheel, live A/B levels, signed steps (800 per wheel turn).")
print("A new line prints only when something changes.\n")

try:
    last = None
    while True:
        line = status()
        if line != last:
            print(line, flush=True)
            last = line
        time.sleep(0.05)
except KeyboardInterrupt:
    print("\n\nFinal steps (forward should be positive on every wheel):")
    for n, r in rotors.items():
        s = FORWARD_SIGN * r.steps
        print(f"  {n}: {s:+d}  ({s / 800:+.2f} turns)")
