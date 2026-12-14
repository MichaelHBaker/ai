# Robot project — read this first

Mecanum-wheel robot: Raspberry Pi 5 + AI HAT+ 2 (Hailo-10H), two Camera Module 3 Wide,
four Pololu 37D motors with encoders on two Cytron MDD10A drivers, four HC-SR04 ultrasonics
behind two LC757 level shifters. 3S LiPo → 25A fuse → rocker switch → XT60 bus →
MDD10As and a Pololu D24V50F5 buck (5V, 5A) that powers the Pi through the GPIO header.

## Before anything else
1. Run `git fetch origin main` and work from the latest `main`. Session branches can start
   from an old commit; reading stale files has caused wrong wiring advice before.
2. Read `OPEN_ITEMS.md` in full before answering anything. End every first answer
   with ONE open item: the one most relevant to the question, or if none is
   relevant, the most important one (items marked "blocks" come first).
3. Git: reading is fine and expected (fetch, pull, log, status, diff). Claude commits and
   pushes robot code and docs to `main` itself (owner's standing OK, Dec 5 2026), then
   tells the owner to `git pull` on the Pi. Stage files BY NAME only — never `git add -A`
   or `git add .`: the repo folder holds private documents that must never be committed.
   Never commit face data or `tests/stereo_cal.json`. No branches, PRs, amends, rebases or
   force-pushes unless the owner asks.

## Robot lessons archive
`hardware/ROBOT1_LESSONS.md` is also archived in `C:\dev\robot-lessons\lessons\robot1_robbie.md`
(private repo MichaelHBaker/robot-lessons), which every new session reaches through the
user-level `robot-lessons` skill ("review all prior lessons"). After changing
ROBOT1_LESSONS.md, copy it there too, then commit and push that repo.

## How the owner likes to work
- One step at a time. Numbered steps, exact commands, then wait for the result.
- Ask for meter readings or command output rather than assuming.
- At the end of a working session, offer an updated `OPEN_ITEMS.md`.

## Source of truth for wiring — check before giving ANY wiring advice
- `hardware/phase_1/claude_output/Sensor_Wiring_Reference.xlsx` (read with Python openpyxl)
  - Sheet "Sensor Wiring": every conductor, battery to device, with status. The long
    notes at the bottom (junction hardware, GND paths, testing gotchas) matter — read them.
  - Sheet "Pi Pin Map": all 40 header pins and who owns each.
- MASTER PIN TABLE in `hardware/phase_1/chassis_v3.scad` (search "MASTER PIN TABLE").
  The spreadsheet is transcribed from it; if they disagree, flag it.
- Never assume a pin is free. If advice would change a pin, say so and flag that the
  spreadsheet and SCAD table both need updating.
- Pins 27 and 28 (GPIO 0/1) are the HAT EEPROM bus — never use.

## Quick reference (verify against the sources above before relying on it)
- Motors (BCM): r_f PWM19/DIR24, r_b PWM18/DIR23, l_f PWM13/DIR27, l_b PWM12/DIR17.
  Front motors are on MDD10A channel 2, rear on channel 1 (both drivers, Oct 2026).
  MDD10A_R signal GND → pin 20, MDD10A_L signal GND → pin 30.
- Pi power: 5V on pins 2 and 4; buck return split over GND pins 6 and 34.
- Encoders run at 3.3V (VCC riser pin 17, GND riser pin 9). Left-side mirror is done in
  software (left motors forward_dir=0, enc A/B swapped in code) — never swap wires for it.
- GeeekPi breakout even-row strip: terminal N = pin 2N. It has FIVE terminals labelled
  GND (pins 6, 14, 20, 30, 34) — count terminals, don't trust the label alone.

## Orientation
Owner stands at the robot's rear, looking forward over it (robot faces away from owner):
owner's left = robot left. Wheels: LF, RF, LR, RR.
Code names: mtr_l_f, mtr_r_f, mtr_l_b, mtr_r_b (b = back = rear).

## Safety rules
- Safe power-up order for any new or disturbed wiring:
  1. Logic only — unplug the MDD10A feeds (XT60 #1 = right, #2 = left on the BFRC bus).
  2. Dry-run tests with a meter on the outputs. PWM pins must be low: `tests/run.sh` now
     pulls 12/13/18/19 down and checks all four read lo before every test, and refuses to
     start otherwise — no separate `pinctrl get` step needed when using it.
  3. Only then motor power, robot on a stand, wheels off the bench.
- The rocker switch breaks battery POSITIVE only. Negative stays connected. For real
  isolation UNPLUG THE BATTERY (preferred, owner Dec 2026): it breaks both poles and is the
  easiest to reach. Pulling the 25A fuse also works but breaks positive only.
  `sudo poweroff` (or say "shut down" twice) first and wait for the Pi's LED to turn
  solid red. The pack side is the female
  T-plug (shrouded contacts) — no cover needed; the robot-side male blades are dead once
  unplugged.
- GPIO breakout (GeeekPi) orientation: the 5V/5V/GND end goes AWAY from the USB/Ethernet
  ports. Rotated 180° it puts buck 5V onto pin 39 (GND) and pin 37 (GPIO 26) — a dead
  short. Suspected cause of a dead Pi 5 in Oct 2026.
- gpiozero leaves the PWM pins floating (`ip pn`) when Python exits, even if the script
  calls `pinctrl` itself. Run every motor/GPIO test through the wrapper:
  `bash tests/run.sh tests/<test>.py` — it pulls 12/13/18/19 down on every exit incl.
  Ctrl-C and SSH drop (verified on the Pi Dec 1 2026). Don't use the old
  `python3 ...; for p in ...` one-liner: Ctrl-C skips its pull-down.
- Before cutting power: `sudo poweroff` or "shut down" twice, wait for the LED to turn red.
- Beep-test a new breakout on all 40 pins before wiring it (one had an open IO13 trace).
- Never power the Pi from USB-C and the buck at the same time.
- If the breakout is off the Pi, the MDD10A PWM inputs float and the motors can run at full
  speed. Motor power stays off unless the full stack is seated.
- Cross-branch ground measurements only work with the breakout seated on the Pi — the
  buck return (pins 6/34) and the sensor ground (pin 14) meet only inside the Pi.

## Connection rules (owner preference)
- Screw, pressure (lever/IDC) or solder connections only. No DuPont for new work.
- Do not tin wire ends that go into screw clamps.

## Operating sequence (Dec 12 2026)
1. Rocker ON, press the speaker's button (it cannot be woken from software).
2. The `robot-voice` service starts `tests/head_voice.py` at boot; it says "hi! I am
   Robbie." then, slowly, "we can play, if you say, let's play!" ("ready" with greeter.KIDS
   off). "let's play" starts the catch game; "stop playing" / "stop" ends it.
3. "see me" -> "yes, 12 feet" / "yes, NAME, 4 feet" / "no ..."
4. "shut down", then again within 20 s of "say it again to power off" -> Pi powers off; LED turns solid red; rocker OFF; battery to charger.
The service owns the cameras and mic: `sudo systemctl stop robot-voice` before any other
test (it starts again at the next boot). Logs: `journalctl -u robot-voice -f`.
Install/update: `bash service/install.sh` (also adds sudoers rules allowing only
`systemctl poweroff` and `systemctl restart|start|stop robot-voice` without a password).
Claude deploys over ssh itself: `ssh robot 'cd ~/ai && git pull && sudo -n systemctl restart
robot-voice'` - but FIRST check the robot is not playing: the last `[move]` line of
`journalctl -u robot-voice --since "-2 min"` must be missing or be `chase finished: ...`
(just counting `[move]` lines also catches a game that has already ended - two false
"playing" on Dec 12). If unsure, ask the owner. Dec 12 2026 a restart stopped a live chase
at duty 0.40 (it stopped safely, but mid-game). Never restart it by killing the process: a clean exit does NOT restart
(Restart=on-failure) and leaves the service stopped.

## Bring-up checks (fresh Pi)
- Raspberry Pi OS 64-bit (desktop image, Dec 2026), user `michael`, host `robot.local`,
  repo at `~/ai`. Wi-Fi "Lighthouse" (case-sensitive). From the laptop: `ssh robot`
  (key login, `Host robot` in `~/.ssh/config`).
- `rpicam-hello --list-cameras` → two imx708_wide (add `-n` to rpicam-still: no monitor)
- `lspci` → Hailo-10H
- `cat /sys/class/thermal/cooling_device*/type` → pwm-fan. If missing, the fan node is
  disabled: add `dtparam=cooling_fan=on` under `[all]` in `/boot/firmware/config.txt` and
  reboot (needed on the Dec 2026 card). Then `bash tests/run.sh tests/cooler_test.py`.
- Python: venv with `--system-site-packages` so gpiozero/lgpio/picamera2 are visible.
