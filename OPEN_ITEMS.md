# Open items — work in progress

Read at the start of every session. Update as items close; delete closed items.
Last updated: 2026-12-13.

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

Before cutting power: `sudo poweroff` (or say "shut down" twice) and wait for the LED to turn red.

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
3. DONE Dec 3: deck screwed down (top deck final); `encoder_rev_test.py` ALL PASS after
   the close-up (801-805). Camera bar, both cameras, USB speaker and USB mic fitted.
4. DONE Dec 3: Hailo software. `sudo apt install dkms hailo-h10-all`, reboot;
   `hailortcli fw-control identify` → HAILO10H, firmware 5.1.1. H10 models are in
   `/usr/share/hailo-models/*_h10.hef` (yolov8m, yolov11m, yolov8m_pose, yolov5n_seg,
   resnet_v1_50).
5. Reconnect sonars (GND → pin 14, TRIG/ECHO per the pin table) and run
   `bash tests/run.sh tests/sonar_test.py`. Deferred by the owner Dec 3.

## 2a. Vision, audio and first autonomous driving (Dec 3 2026 — working)

Facts to keep:
- **Camera 0 = robot RIGHT, camera 1 = robot LEFT** (owner confirmed). Both are mounted
  UPSIDE DOWN on the bar: every script applies `Transform(hflip=1, vflip=1)`.
- Lens spacing 150 mm (`CAM_BASELINE` in chassis_v3.scad). The speaker front sticks out
  2 in ahead of the lens plane and is the robot's front-most point.
- Audio: mic = "USB PnP Sound Device", speaker = "USB2.0 Device" (also lists a capture
  device). Card NUMBERS change when a USB device re-enumerates (speaker went 3 → 2 after a
  power-cycle), so `voice_bottle.py` finds them by name; `audio_test.py` still takes
  numbers. Audio test PASS, slight hiss. The speaker has its own battery and a PC-mode
  button: if it vanishes from `aplay -l`, it is off or flat.
- Stereo calibration on the Pi in `tests/stereo_cal.json` (not in git): 3 taped points,
  bottle 1.33 m → 84.0 px, person 2.44 m → 47.5 px, bottle 0.457 m → 239.8 px;
  fit F_PX 722, D0 2.9 px, all within 1%. Re-create with
  `bash tests/run.sh tests/stereo_range.py --fit 1.33 84.0 2.44 47.5 0.457 239.8`.
- Detection range for a clear Pepsi bottle on this rug: confirmed at ~1.7 m, not at 2.4 m.

New scripts (all via `bash tests/run.sh ...`; view at http://robot.local:8000/):
- `cam_stream.py` — both cameras side by side, no AI.
- `cam_detect.py` — both cameras + Hailo boxes (yolov8m_h10); reusable `run()`.
- `stereo_range.py` — distance + bearing of objects seen by both cameras; `--fit` / `--cal`.
- `roll_to_bottle.py` — roll forward, stop on first bottle sighting (per-wheel balance).
- `approach_bottle.py FRONT_IN [GAP_IN]` — search, steer, stereo hand-off at 0.45 m,
  encoder finish. Results with `2`: 1.75, 1.75, 1.9 in for a 2 in target.
- `voice_bottle.py` — say "bottle" → runs `approach_bottle.py 2` (~2 in gap, Dec 3);
  "stop" / "halt" / "freeze" aborts (motors off, clean exit). Offline Vosk, model at
  `~/models/vosk-model-small-en-us-0.15` (fetched from the Hugging Face mirror
  grimso/vosk-models — alphacephei.com stalled; size matched, 41,205,931 bytes);
  `espeak-ng` for spoken replies. Over motor noise one "stop" was missed once; the
  battery T-plug stays the real emergency stop.

Lessons:
- Mecanum drift: left-vs-right encoder balance held the sides within 1 mm but it still
  crabbed right (front/rear mismatch on a side = sideways slide). Per-wheel balance
  against the four-wheel mean fixed it (~0.5 in over 1 m).
- Ranging while moving: tag each range with the encoder travel at frame CAPTURE time
  (~23 mm correction at 0.25 duty). Plus `STOP_TRIM_M = 0.025` empirical; re-tune if
  speed, floor or wheels change.
- Boxes cut off by the frame edge give nonsense disparity — skipped.
- The datasheet focal length (546 px) was wrong; always calibrate against taped distances.

## 2c. Power: battery lost to over-discharge, no low-voltage protection (OPEN)

- Dec 4 2026: the Zeee 3S 5200 mAh pack read 0.76 / 1.26 / 0.82 V per cell (2.875 V total)
  and the charger refused it ("CELL ERROR VOLTAGE INVALID"). Retired — taped, for recycling.
  Replaced by the same Zeee pack (Amazon); in use from Dec 11.
- Why it went so low: nothing in the power chain cuts off. The Pi stack draws ~0.8-1.1 A
  from the pack (8-12 W) whenever it is on, i.e. ~15-20 %/hour, empty in ~5-6 h; driving
  60 m used only ~2-4 %. The buck keeps converting far below 3.0 V/cell. Cause of the
  final drain-to-zero (rocker left on? a path around the rocker?) NOT FOUND.
- Owner's rule from Dec 11: battery goes on the charger after every session (unplug the
  T-plug). Budget ~4 h of Pi time per charge.
- Options not yet done: LiPo voltage alarm on the balance lead (~$7, link was given);
  inline low-voltage cutoff on a T-plug adapter (20 A+, must work down to 9 V); bench
  supply (Jesverty SPS-3010 + female T-plug lead) for desk work. With the rocker OFF the
  bench supply's ammeter should read 0.00 A — anything else is the leak.
- 5 V rail baseline (`vcgencmd pmic_read_adc EXT5V_V`): battery via buck 4.82-4.84 V idle,
  4.73 V with both cameras + Hailo; USB-C 5.11-5.13 V. Battery boot left `throttled=0x50000`
  (under-voltage + throttling occurred once since boot, not ongoing; under load still
  no "now" bits). SEEN AGAIN on a battery boot Dec 12 (16:16, during a game) - so it
  recurs, not a one-off. Watch it; if `get_throttled` ever ends in 5, find the loss (meter at
  buck VOUT vs pin 2-6 and pin 4-34).
- USB-C desk power works (cameras + Hailo, 0x0) ONLY with the buck's 5 V leads pulled
  from both splitter blocks and taped: the buck output would otherwise be back-fed.

## 2b. Recognise people, then take commands from them (IN PROGRESS — owner's goal)

Plan: (1) Hailo finds "person" — done; (2) face recognition on the CPU (OpenCV YuNet +
SFace) — `tests/faces.py` written Dec 3, NOT yet run; (3) voice commands accepted only
while an enrolled face is in view; (4) later, Gemma on the Pi CPU for free-form commands
(Gemma 4 is not supported on the Hailo-10H as of Dec 2026; reviews found the Pi 5 CPU
often faster than the 10H for LLMs anyway).
- DECISION Dec 3 (owner): people get down to camera level. The cameras sit ~4 in off the
  floor; a standing adult's face is out of frame until ~90 in away (seen at 40 in: shins).
- Face data is biometric: `~/faces` on the Pi only (mode 700), never in git; enroll only
  people who agree.
- Dec 5 CHANGE OF PLAN (owner): no recognition for now. Goal: the owner's 3- and 5-year-old
  grand-nephews stand across a room, say "see me"; if the robot answers yes they can say
  "come" and it drives to them.
- `tests/head_gate.py` (face DETECTION only, nothing stored): YuNet on the CPU on both
  cameras' full 1280x720 frames; a "head" = a moving face matched in both cameras within
  MAX_IN. Lessons: Hailo "person" boxes failed (box top always cut off at camera height
  ~4 in); the Hailo-10H card has no face model (scrfd/personface are 8L only); painted
  faces on the wall count as faces -> faces still for 3 s are ignored; the two cameras
  differ ~50 px vertically (one pitched ~4 deg; range unaffected) -> DY_OFFSET.
- `tests/head_voice.py`: say "see me", it answers "yes, 32 inches" / "yes, 12 feet" / "no"
  + why (range 25 ft). 32 in confirmed by tape. Speaker kept awake by an inaudible hum.
- Dec 11: "see me" works across the room (yes at 9, 10, 12, 14, 15 ft). Fixes that got it
  there: fixed focus 0.5 dioptre (continuous AF locked on the speaker), SPEAKER MOVED to
  the back of the camera bar (it blurred into the left camera's view), score 0.5. The LEFT
  camera is still pitched ~4 deg down (face sits ~50 px higher in it; a standing child
  closer than ~6-7 ft drops off its top edge). Board can't tilt 4 deg in its slot - check
  whether the lens module sits crooked on the board.
- Dec 11: recognition added (`head_gate.py enroll NAME` / `list`; SFace on the RIGHT
  camera, faces >= 70 px ~ 4-6 ft); model ~/models/face/face_recognition_sface_2021dec.onnx
  still to download + first enroll not yet tested. Children: parents' OK first.
- Dec 11: autostart DONE - `robot-voice` service (see CLAUDE.md "Operating sequence");
  "shut down" twice powers off (verified, LED red). The speaker still needs its button:
  replacement = USB-audio speaker with no battery/button (Adafruit 3369 suggested); then
  change SPEAKER_NAME in voice_bottle.py and make a new mount.
- Dec 11: GREETING works end to end (tests/greeter.py, runs in the robot-voice service).
  Standing person walking up (Hailo person box growing, or cut off at the top) -> "please
  kneel down so I can see your face"; unknown face far -> "come closer so I can recognize
  you" + "closer"/"a little closer"; close -> "look me right in the eye" + "now slowly turn
  your head" (20 samples, ~20 s, in memory only); "what is your name?" -> "did you say
  NAME?" -> yes -> saved ~/faces/NAME.npy; known face -> "hello NAME"; that person
  standing up -> "NAME, do you want to play with me?" -> yes (yeah/sure/okay) -> PLAY
  mode until "done playing": the biggest person box (legs) is the player - "see me"
  answers "I see your legs, on my left/straight ahead/on my right", "where did you go?" /
  "there you are". Verified Dec 11 at all positions after LETTERBOXING the Hailo input
  (squashed 16:9 -> square scored legs 0.35-0.83, letterboxed 0.82-0.94; threshold 0.35).
  Assumes one person in view. Play mode does nothing yet - next: what to play.
  Names must be listed in ~/faces/names.txt (Pi only). SFace model downloaded Dec 11
  (correct URL has /face_recognition_sface/ folder). Owner enrolled as michael.
- Dec 11-12: the face greeting is OFF (`greeter.KIDS = True`): see 2d, the kids' catch
  game, which uses no faces or voice prints. The face code is still there (KIDS = False).
- (Old next step, for recognition later) download the models on the Pi, then check OpenCV >= 4.8:
      mkdir -p ~/models/face && cd ~/models/face && wget https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx && wget https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx && ls -l
      ~/ai/.venv/bin/python -c "import cv2; print(cv2.__version__)"
  (expect ~230 KB and ~37 MB; a few hundred bytes = failed download). Then
  `bash tests/run.sh tests/faces.py enroll michael`, then `... faces.py watch`.

Other options later: pose (`yolov8m_pose_h10`, follow-me), "what do you see?" spoken back
with distances, sonars.

## 2d. Kids' catch game (Dec 11-13 2026 — working, owner: "felt good")

How it runs now (`tests/head_voice.py` + `tests/greeter.py` + `tests/drive.py`, in the
robot-voice service):
- Start-up: "hi! I am Robbie." + "we can play, if you say," + "let's play!" - the last
  two slowly, word by word (Dec 12: at normal speed "play" sounded like "pay"; owner:
  "sounds clear"). It asks nothing on its own any more (no "do you want to play?").
- "let's play" (or "play with me") -> "yay! I am going to catch you!" -> chases the
  nearest legs (Hailo person, score >= 0.5), stops ~1 ft from the toes ("got you! run
  away!"), waits 3 s and until the legs move away, goes again.
- Ends on "stop playing" / "done playing" / "all done" / "stop" (any voice), or nobody
  seen for 30 s ("bye bye. come back soon"). "stop play" with no game running ->
  "we are not playing. say, let's play, to play" (it used to say nothing).
- "shut down" works in every mode: the 2nd must come within 20 s after "say it again to
  power off" has been spoken (Dec 12: was 10 s from the 1st, and a 2nd 11 s later was
  taken as a new 1st - four times in a row).
- Turning is pulse-and-look (learned deg/m ~175-380); legs lost at the edge -> search
  pulses that way, a search pulse stops as soon as legs show up.
- Speed: full speed beyond 48 in, slowing in a straight line to 0.22 at 24 in, blind
  finish on the encoders. Not closing in -> top speed +0.05 every 2 s, 0.40 up to 0.55
  (reached 0.50 on Dec 12, felt good). "you are too fast for me!" only after 30 s / 6 m
  of forward driving.
- Stuck: driving forward with the wheels hardly turning, OR 3 turn pulses that barely
  move the view, OR a pulse that cannot finish in 2 s -> back off 8 cm, "oops! something
  is in my way".

Removed Dec 12 (owner), all in git history:
- Camera obstacle detection (Hailo non-person objects + the stereo floor check,
  `tests/floor_check.py`, up to 257ac5f): it stopped the chase for far or imaginary
  things. `~/ai/tests/floor_cal.npy` is still on the Pi, unused.
- Everything "home": "go home now", "start here", the saved path `~/.robot_path.json` and
  the path replay. `come_home.py` is now `drive.py` (come + chase).

Clock (Dec 12): the Pi boots with the wrong time; when Wi-Fi syncs it (NTP) the clock
jumps. A jump of 25 s mid-chase looked like "no picture for 25 s" -> "where did you go?",
"oops, I have to stop" after 3 cm. All timers in drive/head_voice/greeter/head_gate now
use `clock()` = time.monotonic() + 1e9 (never jumps, shared across processes). Never use
time.time() for timing in this code. Log timestamps (strftime) are still wall clock.

Open:
- **Untested since Dec 12 fixes:** a game started in the first minute after power-on
  (clock fix), and "shut down" said twice ~10 s apart.
- **Without Wi-Fi:** should work (Vosk, espeak, Hailo, motors all local; the service
  needs only network.target), but never tried. Lost: ssh/deploys/log reading, the stream
  at robot.local:8000, the clock sync (log times may be wrong). Try once away from the
  router: greeting + one game.
- **No obstacle sensing at all** now - it runs into things (it hit a mirror Dec 11) and
  only reacts after contact. Sonars (item 2, step 5) are the obvious next step.
- **The Pi's journal is lost at every reboot** (no persistent journal), so a crash
  before a reboot leaves no log. Fix on the Pi, once:
      sudo mkdir -p /var/log/journal
      sudo systemctl restart systemd-journald
- Mic peak reads 32767 (clipping; AGC on, gain at max) - not acted on. Words are
  sometimes misheard ("stop playing" -> "stop i", "go home now" from nothing).
- Top speed 0.55 has never been reached; watch it the first time, with kids around.
- Untested: "come to me" (face-greeting mode only, KIDS = False).

Deploying (owner OK Dec 12): `bash service/install.sh` added a sudoers rule for
`systemctl restart|start|stop robot-voice`, so Claude pulls and restarts over ssh - only
after checking the log shows no game running (see CLAUDE.md).

## 3. Claude memory on the owner's PC blocks `git fetch` (CLOSED Dec 5)

Memory note and CLAUDE.md updated: Claude fetches, and commits + pushes robot code itself
(owner's standing OK), staging files by name only.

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
