# Robbie — mecanum robot on a Raspberry Pi 5 + Hailo-10H

Self-built learning robot: four Pololu 37D gearmotors on mecanum wheels, two Camera
Module 3 Wide (stereo), AI HAT+ 2, USB mic and speaker, 3S LiPo, 3D-printed PETG chassis.
Everything runs offline on the Pi.

**Status (Dec 2026):** robot 1 is built and final. At power-on it says "hi! I am Robbie"
and plays a voice-controlled catch game ("let's play" / "stop playing"); "shut down" said
twice powers it off. Robot 2 is in the concept stage.

## Start here

| Read | For |
|---|---|
| `CLAUDE.md` | Safety rules, wiring sources of truth, operating sequence, deploying |
| `OPEN_ITEMS.md` | What is open now, measured numbers, recent decisions |
| `hardware/ROBOT1_LESSONS.md` | Design summary, what worked, what to change for robot 2 |
| `hardware/phase_1/chassis_v3.scad` | Geometry plus BOM, master pin table, power architecture |
| `hardware/phase_1/claude_output/Sensor_Wiring_Reference.xlsx` | Every wire and every Pi pin |

## Layout

- `tests/` — the robot's software (run everything via `bash tests/run.sh tests/<x>.py`).
  The live program is `head_voice.py` + `greeter.py` + `drive.py` + `head_gate.py`.
- `service/` — the `robot-voice` systemd service and its installer.
- `hardware/phase_1/` — robot 1 chassis (OpenSCAD source, STLs, slicer config bundle,
  wiring spreadsheet, print-analysis scripts).
- `learning/`, `calibration/`, `datasets/` — early learning exercises (2024-2025).
- `session_notes.md` — history up to Dec 2025, kept for reference only.

The previous version of this file (a Dec 2024 Phase 0 purchase log) is in git history.
