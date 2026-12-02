#!/usr/bin/env python3
"""Motor + encoder test: spin each wheel exactly ONE turn, counted by its encoder.

Proves PWM/DIR drive and encoder A together, one motor at a time, single pass.
Needs MOTOR POWER: follow the safe power-up order in CLAUDE.md, robot on a stand.

    bash tests/run.sh tests/encoder_rev_test.py

Watch each wheel: it should turn ~one revolution, forward. For a no-motor wiring
check of A and B on all four encoders, use tests/enc_check.py instead.
"""
import time
from gpiozero import PWMOutputDevice, DigitalOutputDevice, DigitalInputDevice

# Pin map (BCM) per the MASTER PIN TABLE in hardware/phase_1/chassis_v3.scad.
# forward_dir: right wheels forward on DIR HIGH, left on DIR LOW (software mirror).
MOTORS = {
    "mtr_r_f": {"pwm": 19, "dir": 24, "enc_a": 5,  "forward_dir": 1},
    "mtr_r_b": {"pwm": 18, "dir": 23, "enc_a": 25, "forward_dir": 1},
    "mtr_l_f": {"pwm": 13, "dir": 27, "enc_a": 20, "forward_dir": 0},
    "mtr_l_b": {"pwm": 12, "dir": 17, "enc_a": 16, "forward_dir": 0},
}

# Pololu 37D: 64 CPR (full quadrature) x 50:1 = 3200 quadrature counts per wheel turn.
# We count only A RISING edges = 1/4 of that = 800 per wheel turn.
# (Measured Dec 1 2026: 793 for one marked hand turn; 800-810 under power.)
COUNTS_PER_REV = 800
# PASS = reached 800 within TIMEOUT_S, at most TOLERANCE over when power was cut.
# The coast after power-off (~40-50 counts at SPIN_DUTY, Dec 2 2026) is reported, not judged.
TOLERANCE = 0.05
PWM_FREQ = 1000         # same as wheel_test.py
SPIN_DUTY = 0.45        # moderate speed -- keeps encoder pulse rate trackable
TIMEOUT_S = 10


def spin_one_revolution(name, pins):
    pwm = PWMOutputDevice(pins["pwm"], frequency=PWM_FREQ)
    direction = DigitalOutputDevice(pins["dir"])
    encoder = DigitalInputDevice(pins["enc_a"])
    count = 0

    def _tick():
        nonlocal count
        count += 1

    encoder.when_activated = _tick
    direction.value = pins["forward_dir"]
    try:
        pwm.value = SPIN_DUTY
        start = time.time()
        timed_out = False
        while count < COUNTS_PER_REV:
            time.sleep(0.005)
            if time.time() - start > TIMEOUT_S:
                timed_out = True
                break
        pwm.off()
        at_stop = count
        elapsed = time.time() - start
        time.sleep(0.3)             # let it coast to a stop
    finally:
        pwm.close()
        direction.close()
        encoder.close()

    coast = count - at_stop
    ok = (not timed_out) and at_stop <= COUNTS_PER_REV * (1 + TOLERANCE)
    if timed_out:
        note = f"TIMED OUT at {at_stop} - check encoder A wire/pin"
    else:
        note = f"{at_stop} at power-off in {elapsed:.1f}s, +{coast} coast = {count} total"
    print(f"  {name}: {note}  {'PASS' if ok else 'FAIL'}")
    return ok


def main():
    print(f"Spinning each wheel one turn forward ({COUNTS_PER_REV} A-rising counts).\n")
    results = {name: spin_one_revolution(name, pins) for name, pins in MOTORS.items()}
    failed = [n for n, ok in results.items() if not ok]
    print("\nALL PASS" if not failed else f"\nFAILED: {', '.join(failed)}")


if __name__ == "__main__":
    main()
