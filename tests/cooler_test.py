#!/usr/bin/env python3
"""Cooler test: load all 4 CPU cores and watch SoC temperature and fan state.

Touches no GPIO, so it is safe with the MDD10A feeds connected. Run it through the
wrapper anyway, so the PWM pins are checked lo before and pulled down after:

    bash tests/run.sh tests/cooler_test.py [seconds]      (default 60)

Pass: the fan steps up (cur_state > 0) as the SoC warms, and temperature levels off
instead of climbing toward the 80+ C throttle point.
"""
import glob
import multiprocessing
import sys
import time

TEMP = "/sys/class/thermal/thermal_zone0/temp"


def read(path):
    with open(path) as f:
        return f.read().strip()


def find_fan():
    """Return the cooling_device dir whose type is pwm-fan (its index can vary)."""
    for dev in sorted(glob.glob("/sys/class/thermal/cooling_device*")):
        try:
            if read(f"{dev}/type") == "pwm-fan":
                return dev
        except OSError:
            pass
    return None


def burn(seconds):
    end = time.time() + seconds
    while time.time() < end:
        pass


def main():
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    FAN = find_fan()
    if FAN is None:
        found = [f"{d}: {read(d + '/type')}" for d in
                 sorted(glob.glob("/sys/class/thermal/cooling_device*"))]
        print("FAIL: no pwm-fan cooling device - the OS does not see the fan.")
        print("Cooling devices present:", found or "none")
        print("Check the fan cable is in the Pi 5 FAN header, then reboot.")
        sys.exit(1)
    fan_type = read(f"{FAN}/type")
    fan_max = read(f"{FAN}/max_state")
    print(f"Cooling device: {fan_type} (states 0-{fan_max}). Loading 4 cores for {seconds}s.\n")

    procs = [multiprocessing.Process(target=burn, args=(seconds,)) for _ in range(4)]
    for p in procs:
        p.start()
    peak_fan = 0
    try:
        start = time.time()
        while any(p.is_alive() for p in procs):
            temp = int(read(TEMP)) / 1000
            fan = int(read(f"{FAN}/cur_state"))
            peak_fan = max(peak_fan, fan)
            print(f"  t={time.time() - start:4.0f}s  SoC {temp:5.1f} C  fan state {fan}")
            time.sleep(5)
    except KeyboardInterrupt:
        print("\nStopping load...")
    finally:
        for p in procs:
            p.terminate()

    print(f"\nPeak fan state: {peak_fan}/{fan_max} -> "
          f"{'fan responded' if peak_fan > 0 else 'FAN NEVER CAME ON - check fan / thermal config'}")


if __name__ == "__main__":
    main()
