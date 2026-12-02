# Open items — work in progress

Read at the start of every session. Update as items close; delete closed items.
Last updated: 2026-12-02.

## 1. GPIO pull-downs are lost when a script exits (CLOSED Dec 2 — software fix, risk accepted)

When a gpiozero script exits, the PWM pins go back to input with NO pull (`ip pn`), so the
MDD10A PWM inputs float while motor power is on. gpiozero resets them at Python exit even if
the script itself calls `pinctrl`, so the pull-down must run AFTER Python exits.

DONE (Dec 1): `tests/run.sh` wrapper. Always run tests as:

    bash tests/run.sh tests/<test>.py

Verified on the Pi: `pwm_hold_all.py` stopped with Ctrl-C → all four pins `ip pd | lo`.
Covers normal exit, crash, Ctrl-C, SSH drop. Does NOT cover SIGKILL, Pi power loss, or the
breakout off the Pi. (The old `python3 ...; for p in ...` one-liner is retired: Ctrl-C
skips its pull-down.)

Before cutting power: `sudo poweroff` and wait for the green LED to stop.

Also DONE: `run.sh` pulls the pins down and checks all four read lo BEFORE each test.
Boot state already has the pull-downs on (`no pd` after a fresh boot, seen Dec 1), so the
`config.txt` gpio line is not needed.

DECISION Dec 2 2026 (owner): the software solution is sufficient; hardware pull-down
resistors at the MDD10A inputs are NOT being fitted, and the top deck is being screwed
down. Accepted residual risk — the PWM inputs can float with motor power on only if:
the wrapper is SIGKILLed, the Pi loses power or crashes hard, or the breakout is off the Pi.
Mitigation: keep the existing rules — motor power off unless the full stack is seated; unplug
the battery for real isolation (breaks both poles). Revisit only if the deck is opened for another reason.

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
- Breakout was loose on the short HAT header pins (bad contact, 0 V readings); now screwed
  down with the screws/spacers supplied with it. Firm.
- Sudo asked for a password: the re-image never created `010_pi-nopasswd`. Added
  `/etc/sudoers.d/020_michael-power` (NOPASSWD for poweroff/reboot only).
- **Encoders reconnected and all 8 A/B wires verified** with `tests/enc_check.py`
  (hand-spin, logic only): each wheel moves only its own A and B. One fault found and fixed:
  RF B (pin 31) was open — bad screw clamp at the Pi, cured by re-stripping/re-clamping.
  All A/B wires carry a 1:1 solder splice below deck 1 (now in the spreadsheet).
- Counts per wheel turn measured: 793 A-rising edges for one marked RF turn → 800 per turn
  (3200 full quadrature). `power_test.py` had `COUNTS_PER_REV = 3200` while counting A
  rising only, i.e. 4 turns; fixed to 800.
- **Motor-powered encoder run PASSED**: r_f 810, r_b 800, l_f 807, l_b 802 (target 800).
- `power_test.py` split into three single-purpose tests: `encoder_rev_test.py` (one wheel
  turn per motor, PASS/FAIL, motor power), `cooler_test.py` (CPU load + fan state),
  `audio_test.py` (mic → speaker; card numbers as args). Mic and speaker not connected yet.

Remaining, in order:
1. `encoder_rev_test.py` ALL PASS Dec 2 2026 (803-805 counts at power-off, +39-48 coast,
   0.7 s per turn at 45% duty); `run.sh` pre-start lo check confirmed working. All four
   wheels confirmed turning FORWARD by eye. DONE. Cooler: on the new card the fan
   device tree node was `disabled` (no cooling_device, no pwmfan hwmon) although the fan
   was plugged in. Fixed by adding `dtparam=cooling_fan=on` under `[all]` in
   `/boot/firmware/config.txt` (backup `config.txt.bak`). `cooler_test.py` PASSED Dec 2:
   fan state 1 at ~53 C, 2 at ~59 C, SoC levelled at 59-60 C under 4-core load.
2. DONE Dec 2: `tests/enc_check.py` now uses gpiozero `RotaryEncoder` (signed steps, 800 per
   wheel turn). Left-side A/B swap in software confirmed: forward reads the same sign on all
   four wheels — NEGATIVE raw steps, so `FORWARD_SIGN = -1`. Drive code should reuse that
   pin order and sign.
3. Reconnect sonars (GND → pin 14, TRIG/ECHO per the pin table) and run
   `bash tests/run.sh tests/sonar_test.py`.
4. Install the Hailo software (not started). Hardware re-checked on the new card Dec 2:
   `lspci` shows the Hailo-10H; `rpicam-hello --list-cameras` shows two imx708_wide
   (i2c@88000 and i2c@80000). Fan done (see above).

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
