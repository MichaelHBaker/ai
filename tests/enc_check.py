#!/usr/bin/env python3
"""Hand-spin encoder check - LOGIC ONLY, no motor power needed (keep MDD10A feeds unplugged).

Reads A and B on all four encoders and prints live counts. Turn ONE wheel slowly by hand
and check that only that wheel's A and B counts move, both of them.

    bash tests/run.sh tests/enc_check.py        (Ctrl-C to stop)

dir = net quadrature steps (A rising with B low = +1, with B high = -1). Turning a wheel
the robot's forward way should give opposite signs on the right and left side - the
left-side mirror is done in software (enc A/B swapped in code), not in the wiring.
"""
import time
from gpiozero import DigitalInputDevice

# Pins per Sensor_Wiring_Reference.xlsx / SCAD MASTER PIN TABLE (BCM numbers).
ENCODERS = {
    "LF mtr_l_f": (20, 21),   # yellow pin 38, white pin 40
    "RF mtr_r_f": (5, 6),     # yellow pin 29, white pin 31
    "LR mtr_l_b": (16, 26),   # yellow pin 36, white pin 37
    "RR mtr_r_b": (25, 22),   # yellow pin 22, white pin 15
}

counts = {name: {"A": 0, "B": 0, "dir": 0} for name in ENCODERS}
devices = []

for name, (pin_a, pin_b) in ENCODERS.items():
    a = DigitalInputDevice(pin_a)
    b = DigitalInputDevice(pin_b)
    c = counts[name]

    def on_a(c=c, b=b):
        c["A"] += 1
        c["dir"] += -1 if b.value else 1

    def on_b(c=c):
        c["B"] += 1

    a.when_activated = on_a
    b.when_activated = on_b
    devices += [a, b]

print("Turn one wheel at a time by hand. Ctrl-C to stop.\n")
print("Each field: wheel, live A/B levels, A edge count, B edge count, dir.")
print("A new line prints only when something changes.\n")

pairs = list(zip(ENCODERS, zip(devices[::2], devices[1::2])))

def status():
    # Compact (fits ~80 cols): "LF 11 a12 b11 +12" = live A/B levels, edge counts, dir.
    return " | ".join(
        f"{n.split()[0]} {d_a.value}{d_b.value} a{counts[n]['A']} b{counts[n]['B']} "
        f"{counts[n]['dir']:+d}"
        for n, (d_a, d_b) in pairs)

try:
    last = None
    while True:
        line = status()
        if line != last:          # print a new line only when something changes
            print(line, flush=True)
            last = line
        time.sleep(0.05)
except KeyboardInterrupt:
    print("\n\nFinal:")
    for n, c in counts.items():
        print(f"  {n}: A={c['A']} B={c['B']} dir={c['dir']:+d}")
