# Hardware

- `ROBOT1_LESSONS.md` — robot 1 design summary and what to keep / change for robot 2.
- `phase_1/` — robot 1 (chassis v3, built and final Dec 2026):
  - `chassis_v3.scad` — the whole chassis in one file; its comments hold the BOM, master
    pin table, power architecture and print-failure write-ups (see its TABLE OF CONTENTS).
    Pick a part with the `VIEW` string, export STL.
  - `*.stl` — exported parts and fit-test coupons.
  - `PrusaSlicer_config_bundle.ini` — slicer presets (named deck preset pair: see
    ROBOT1_LESSONS.md, "Printing facts").
  - `claude_output/Sensor_Wiring_Reference.xlsx` — every wire and every Pi pin.
  - `claude_output/layer_regime.py`, `check_stl.py`, `check_deck_pair.py` — pre-print checks.
  - `repos/` (not in git) — a stale June 2026 copy of this repo. Do not read or edit it.

Workflow: edit the .scad in OpenSCAD → export STL → slice in PrusaSlicer with the named
presets → print on the Prusa CORE One (0.4 mm nozzle, PETG, smooth PEI, 5 mm brim) →
commit the .scad and .stl together.
