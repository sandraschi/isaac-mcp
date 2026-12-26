# Where the robot twins come from

`nori_a3_sim.usda` and `saschibot_sim.usda` are generated. Do not edit them: change the source
or `scripts/build_twins.py`, then run

```powershell
uv run python scripts/build_twins.py
```

CI rebuilds them and fails if a single byte differs. `SOURCES.json` has the exact version,
commit, licence and checksum of each source.

| Twin | Source | How far to trust it |
|---|---|---|
| Nori A3 | The maker's own model, [Nori-Robotics/nori_description](https://github.com/Nori-Robotics/nori_description) v0.2.0 (1 December 2026), the November 2026 hardware | Joints and limits verified on hardware by Nori Robotics, except 5 extra degrees on shoulder roll and elbow. Masses weighed, 22.9 kg in total. Centres of mass and inertia from CAD. Collision shapes coarse on purpose; head, neck and torso have none. |
| Saschibot | Our own design, `assets/saschibot/models/saschirob.urdf` in [robotcraft](https://github.com/sandraschi/robotcraft) | A plan, not a robot: nothing of it is built. Masses are planned values. Centres of mass are missing, so the 24 kg base counts as lying on the floor and the twin is harder to tip than the real thing would be. Every motor strength in it is the placeholder 100. |

## What is ours

A URDF does not say how stiff a motor is, so these are our choices, the same for both:
motor stiffness and damping, casters that slide instead of swivel, no collisions between a
robot's own parts, the resting pose, the floor and the light. Nori's lift may push 150 N and
saschibot's 400 N. Saschibot's needs 232 N just to hold still.

## Nori's parts and licence

`nori_a3.urdf`, `nori_a3_sim_parts.json` and `../nori_a3_sim.usda` are derived from
nori_description, Copyright 2026 Nori Robotics Inc., and stay under
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): not for commercial use,
share alike. This differs from the licence of the rest of this repository. Changes: the xacro
was unfolded into one file, the CAD parts were reduced from 335,000 to 38,000 triangles, and
both were turned into a USD scene. Nori Robotics says plainly: not manufacturing data, and
not for anything safety-critical.

For the full CAD shapes, clone nori_description and run
`uv run python scripts/build_twins.py --cad FOLDER`. That writes `scenes/nori_a3_cad.usda`
(12 MB), which git ignores.
