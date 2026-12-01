#!/usr/bin/env python3
"""Hold all four motor PWM pins at 30% until Enter, then pull them down.
Dry-run check: MDD10A feeds UNPLUGGED, meter on each PWM terminal, expect ~1V."""
import subprocess
from gpiozero import PWMOutputDevice

PINS = {18: "mtr_r_b", 19: "mtr_r_f", 12: "mtr_l_b", 13: "mtr_l_f"}
pwms = [PWMOutputDevice(p, frequency=1000, initial_value=0.3) for p in PINS]
print("30% on:", ", ".join(f"IO{p} ({n})" for p, n in PINS.items()))
input("Probe each terminal, then press Enter to stop...")
for p in pwms:
    p.close()
for pin in PINS:
    subprocess.run(["pinctrl", "set", str(pin), "ip", "pd"])
print("Stopped, PWM pins pulled down.")
