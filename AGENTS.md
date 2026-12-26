# isaac-mcp - Agent Instructions

## Overview
Isaac-mcp wraps NVIDIA Isaac Sim / Isaac Lab behind an MCP interface.
The server checks for `omni.isaac.core` availability and launches Isaac Sim
as a subprocess via its bundled `python.sh`.

## Environment Variables
- `ISAAC_SIM_PATH` - Path to Isaac Sim install (e.g. `C:/Program Files/NVIDIA/Isaac Sim`)
  Auto-detected from common install locations if not set.
- `ISAAC_MCP_SCENES_DIR` - Custom scene depot directory (default: `./scenes/`)
- `ISAAC_MCP_JOBS_DIR` - Custom jobs directory (default: `./jobs/`)

## Honest status (2026-12-24)
The repo is being rebuilt from a facade into a real Isaac Sim workbench. Read
`docs/superpowers/specs/2026-12-24-isaac-workbench-design.md` before working here: it has
the plan, the list of things that were fake, and a progress table that only marks a row
done when there is evidence. Rule for every agent: no tool, script or page may report
success for work it did not do. Unfinished things answer `not_implemented`.
Simulation is proven on Isaac Sim 6.3 by `tests/test_live_isaac.py` (opt-in: `ISAAC_LIVE=1`,
needs about 8 GB of free GPU memory). Run it after touching the runner, twins or converter.

### Live session (32 tools)
`src/isaac_mcp/session/worker.py` runs inside Isaac's Python and owns the simulation;
`session/__init__.py` starts, finds and asks it; `session_tools.py` are the MCP tools and
`web_sota/backend/routes/session.py` the webapp's door to it. A new ability is a `cmd_*`
method in the worker first, then a tool, then a test in `tests/test_live_session.py` that
checks a number. There is no command that runs code, and there must not be one.
Three traps, each found the hard way: a box of 15 m or more as floor makes robots fall over
(use the plane); sensors are silent while time stands still (see `_render`); a robot must not
load while physics runs (see `cmd_add_model`).

### GPU Tools (2)
gpu_status, free_gpu. `start_sim` refuses with `error_type: gpu_busy` when less than
`min_free_mib` is free; call `free_gpu` first. Never pass `end_pids` the user did not
agree to close.

## Available Tools (55, including the live session and GPU tools above)
### Sim Tools (10)
sim_status, load_scene, spawn_model, start_sim, stop_sim, get_state,
apply_control, list_scenes, list_jobs, isaac_shutdown

### Robotics Pipeline & Active Inference Tools (3)
convert_urdf_to_usd, run_active_inference, isaac_pipeline

### AI Tools (5)
agentic_sim_workflow, natural_language_control, analyze_sim_state,
analyze_sim_logs, discover_model

### Prefab Cards (3, app=True)
show_sim_status_card, show_scenes_card, show_jobs_card

## Twin OpenUSD Stages (`scenes/`)
- `scenes/saschibot_sim.usda` - 30-link, 29-joint Wheeled Telescoping Bimanual (`rust-saschirob-mcp`) with full rest-pose FK, 4-caster support polygon, and `PhysicsDriveAPI`.
- `scenes/nori_a3_sim.usda` - 46-link, 45-joint Nori Robotics A3 (`norirobotics-mcp`) with full rest-pose FK, oriented STL proxy collision boxes, and `PhysicsDriveAPI`.

## 10-Stage Robotics Pipeline (`pipeline/`)
See `pipeline/README.md` for `01_cad_to_usd_blender.py` through `10_mujoco_active_inference_closed_loop.py`.

## Ports
- Frontend: 11048
- Backend: 11049


## Fleet rules: line endings and branches

- Line endings are LF only (UTF-8, no BOM); only `.bat` and `.cmd` keep CRLF. The repo's
  `.gitattributes` (`* text=auto eol=lf`) and `.editorconfig` enforce this; do not remove or
  loosen them. If a tool wrote CRLF, convert your own files back to LF before committing, and
  never commit a whole-file line-ending diff.
- One trunk: work on the default branch. Do not leave `agent/*`, feature or WIP branches behind.
  If a risky change needs isolation, use a short-lived branch or worktree, rebase it onto the
  trunk, merge it and delete it before you finish.
- Before pushing, `git fetch` and rebase onto the remote trunk. Never force-push the trunk.
- Full rules: `mcp-central-docs/templates/agent_kit/AGENTS.md` and
  `mcp-central-docs/standards/GIT_AND_GITHUB.md`.
