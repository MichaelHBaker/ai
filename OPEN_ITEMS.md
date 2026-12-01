# Open items — work in progress

Read at the start of every session. Update as items close; delete closed items.
Last updated: 2026-12-01.

## 1. GPIO pull-downs are lost when a script exits (OPEN — safety)

When a gpiozero script exits, the PWM pins go back to input with NO pull (`ip pn`), so the
MDD10A PWM inputs float while motor power is on. gpiozero resets them at Python exit even if
the script itself calls `pinctrl`, so the pull-down must run AFTER Python exits. Always run
tests as:

    python3 tests/<test>.py; for p in 12 13 18 19; do pinctrl set $p ip pd; done

Before cutting power: `sudo poweroff` and wait for the green LED to stop.

Caveat: Ctrl-C probably skips the `; for p ...` part (interactive bash drops the rest of
the line when Python dies from SIGINT), and an SSH drop kills it too.

Fixes, in order:
1. `tests/run.sh` wrapper (added Dec 1, NOT YET VERIFIED ON THE PI): a separate bash
   process whose EXIT trap pulls the pins down on normal exit, crash, Ctrl-C, SSH drop.
   Usage: `bash tests/run.sh tests/<test>.py`. Verify with `pwm_hold_all.py` + Ctrl-C,
   then make it the standard way to run tests (and update CLAUDE.md's safety rule).
2. Add `gpio=12,13,18,19=ip,pd` to `/boot/firmware/config.txt` (covers boot only).
3. Real fix: 10 kΩ pull-down from each PWM input to signal GND at the MDD10A end (PWM1/PWM2
   and GND clamps, both drivers). Covers every case incl. breakout off. Wiring change —
   update the spreadsheet and SCAD pin table notes.

## 2. Pi 5 bring-up after board replacement (IN PROGRESS)

The original Pi 5 died (suspected cause: breakout fitted rotated 180°) and was replaced with
a new Pi 5 8GB.

Done (as of Dec 1 2026):
- Shop moved. SD re-imaged with Raspberry Pi OS 64-bit (desktop image). Host `robot.local`,
  user `michael`, key login, Wi-Fi "Lighthouse" (case-sensitive). Laptop `~/.ssh/config` has
  `Host robot` (HostName robot.local, AddressFamily inet, IdentityFile ~/.ssh/id_ed25519),
  so `ssh robot` works without a password. Pi has its own GitHub key; `~/ai` cloned; `.venv`
  with `--system-site-packages`.
- First GeeekPi breakout had an open trace (IO13 terminal → header pin 33) and was
  discarded. Replacement beep-tested on all 40 pins.
- All 14 wheel wires moved to the new breakout per `Sensor_Wiring_Reference.xlsx`: power on
  2/4/6/34; MDD10A_R on 18/23/19/24, GND 20; MDD10A_L on 12/17/13/27, GND 30.
- PWM dry run (MDD feeds unplugged): IO18, IO19, IO12, IO13 all ~1 V.
- **Wheel test PASSED**: every motor name drives the correct wheel; right wheels forward on
  DIR HIGH, left wheels forward on DIR LOW. Front motors on MDD10A CH2, rear on CH1.

Remaining, in order:
1. Reconnect encoders (VCC riser → pin 17, GND riser → pin 9, A/B per the pin table) and run
   `tests/power_test.py` (expects 3200 counts per wheel).
2. Reconnect sonars (GND → pin 14, TRIG/ECHO per the pin table) and run
   `tests/sonar_test.py`.
3. On the new SD card, re-check `lspci` (Hailo-10H) and the fan (pwm-fan), then install the
   Hailo software (not started).

## 3. Claude memory on the owner's PC blocks `git fetch` (OPEN — owner action)

A memory note on the PC says "never run git", so local sessions skip the fetch CLAUDE.md
asks for. Fix: in a local session run `/memory`, or tell it "update your memory: reading git
is fine; never commit or push unless I ask." CLAUDE.md now also states this explicitly.

## 4. Housekeeping (owner action, low priority)

- Add `~$*` to `.gitignore` so Excel lock files (`~$Sensor_Wiring_Reference.xlsx`) are never
  committed by `git add .`.
- The original dead Pi 5: keep for a possible warranty claim.
- The discarded GeeekPi breakout (open IO13 trace): mark it or bin it so it never gets
  refitted.

## 5. Design lessons for the next robot (notes, not tasks)

- Electronics on removable plates; secure decks before wiring; service loops.
- Keyed 40-pin IDC ribbon to the Pi instead of a breakout that can be fitted backwards.
- Pluggable screw terminal blocks at every deck crossing (no DuPont).
- SD slot, power button, status LED and USB-C reachable with the robot assembled.
- Label both ends of every wire.
- Beep-test every breakout/adapter pin-to-pin before wiring it.
