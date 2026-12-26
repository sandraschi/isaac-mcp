# isaac-mcp: from facade to Isaac Sim workbench

Date: 2026-12-24. Approved by Sandra in chat on 2026-12-24 ("write it up, start work").
Status: in progress. Progress is tracked in the table at the end, and only rows with
evidence get marked done.

## Intent

isaac-mcp is the fleet's Isaac Sim server. Today it claims far more than it does: no
simulation is proven to run, several tools report success without doing the work, and it
targets Isaac Sim 5.1 while 6.3 is current. Sandra rejected shrinking or retiring it. She
wants the fakes fixed and the repo brought to the level of mujoco-mcp: a large real toolset,
a beautiful and easy webapp, and a good README and help.

The point is a second simulator in the robotics stack that can be trusted and shown.

## Goals

1. Nothing reports success for work it did not do. Unfinished things say `not_implemented`.
2. A real headless simulation on Goliath (RTX 4090), proven by a test that steps physics.
3. Isaac Sim 6.3 on Python 3.12 in its own venv (`.venv-isaac312`).
4. Around 60 tools over one live session: stage and prims, robots, joints, sensors, cameras,
   recording, training, synthetic data, GPU.
5. A webapp people enjoy: live camera view, stage tree, robot library, joint control,
   sensors, training curves, setup wizard, GPU panel, red stop button.
6. The GPU is Isaac's when Isaac runs: a kicker-outer in tools and UI that shows who holds
   VRAM and clears them, and a start guard that refuses to launch into a full card.
7. README, help and docs that match reality, with real screenshots.

## Non-goals

- No arbitrary remote code execution into Isaac by default (NVIDIA's `isaac-sim-remote`
  skill does that; ours is a typed command bridge on 127.0.0.1).
- Not a docs search server (NVIDIA's official MCP server covers that).
- No bundling of Isaac Sim, models or assets in the installer.
- No changes to mujoco-mcp; its patterns are copied, the repo is left alone.

## Anti-goals

- A green badge, success flag or "SUCCESS" log line without a real run behind it.
- A control that opens nothing. A page with canned data that is not labelled MOCK.
- Ending a system process, or any process the user did not pick.

## Constraints

- Windows 11, one RTX 4090 (24 GB) shared with Ollama, LM Studio, browsers and other apps.
- Isaac Sim 6.3 needs Python 3.12 and NVIDIA's license; the MCP server stays on a normal
  Python and only launches the Isaac worker.
- Isaac takes about a minute to boot (much longer on first launch).
- Fleet rules: LF line endings, single trunk, no em dash, ports 11048 (frontend) and
  11049 (backend), agent trailers on commits, stig claim before multi-file edits.

## Approaches considered

A. **One job per simulation, file protocol** (what the repo has, and what mujoco-mcp does).
   Crash isolation is good and the code exists. But every job pays Isaac's boot time, and
   file polling is too slow and too narrow for stage editing, sensors and camera frames.

B. **One long-lived headless worker with a typed command bridge** (chosen). The server
   starts a single Isaac process and talks to it over a local socket with a fixed set of
   commands (open stage, add robot, set joint targets, step, read sensors, grab frame).
   Boot cost is paid once, everything is interactive, and the command set is the tool set.
   A crash kills one worker, which the server restarts; the MCP server itself survives.

C. **Extension inside a GUI Isaac Sim** (whats2000's server and NVIDIA's remote skill).
   Most powerful, but it needs the GUI app running, and the common form is "execute this
   Python", which is exactly the surface we do not want open by default.

Chosen: B, keeping the job folder (logs, state snapshots, recordings) from A for history
and crash forensics. Sandra handed over the how; this is Claude's call.

## Design

### Worker and bridge

- `src/isaac_mcp/worker/` runs under `.venv-isaac312`. It creates `SimulationApp` headless,
  then serves length-prefixed JSON commands on a 127.0.0.1 port chosen by the server.
- Every command has a name, typed arguments and a typed answer. Unknown commands are
  refused. There is no `exec`.
- The server owns the worker's lifecycle through a state machine (absent, starting,
  ready, busy, crashed, stopping), mirroring mujoco-mcp's `state_machine.py`.
- License: the worker does not set the accept flag silently. Acceptance is recorded once
  (Setup page or `scripts/first_launch.ps1`) in a local, gitignored marker.

### GPU kicker-outer (first slice, built now)

- `gpu_status`: the card, free and used VRAM, each holder with pid, label, MiB and kind
  (`app`, `ollama`, `lmstudio`, `system`, `isaac`), and the models Ollama and LM Studio
  have loaded.
- `free_gpu(unload_models, end_pids, need_mib)`: unloads Ollama and LM Studio models
  (their apps keep running), ends only the pids named, never a system process or our own
  worker, and reports before, after and whether `need_mib` is now free.
- Start guard: `start_sim` checks free VRAM against `min_free_mib` (default 8000) and
  refuses with the holder list when the card is too full, instead of launching into an
  out-of-memory crash.
- UI: a GPU page with the VRAM bar, holders, "Unload models" and "End selected" (with a
  confirmation that names what will be closed), plus a chip in the sidebar that turns
  amber or red when Isaac would not fit.

### Tools (target about 60, grouped)

session, stage and prims, assets and robot library, articulation and joints, physics,
sensors (camera, depth, segmentation, lidar, IMU, contact), viewport and recording,
parallel environments, Isaac Lab training, Replicator datasets, sim-to-sim compare,
GPU, jobs and logs, AI helpers, Prefab cards.

### Webapp

Moves from `web_sota/` to `webapp/` (fleet directory standard), npm to Bun, emoji icons
to Lucide. Pages: Dashboard, Setup wizard, Viewport (rendered camera stream beside a
light 3D joint view), Stage tree, Robots, Control (sliders and gamepad), Sensors,
Training, Datasets, Reality gap, Proof ledger, GPU, Jobs, Tools, Skills, Chat, Logs,
Settings, Help. Red stop button in the topbar.

### Two things only this repo does

- **Reality gap**: the same robot and policy in MuJoCo (through mujoco-mcp) and Isaac,
  with a chart of where joint trajectories and contacts diverge.
- **Proof ledger**: each tool shows a badge only when a recorded run on this machine
  backs it (date, Isaac version, log path).

## Truth pass: what was fake and what happens to it

| Item | Was | Becomes |
|------|-----|---------|
| `run_active_inference` | returned hardcoded joint targets as if computed | returns the controller's real log only; no targets, no streaming, until the controller emits them |
| `spawn_model` | copied a file, said "spawned" | renamed in behaviour: reports `staged`, says plainly that nothing was added to a stage until the live session lands |
| `isaac_pipeline run_stage` | `success: true` for stages it never ran | `success: false`, `not_run`, with the command to run by hand |
| `pipeline/03_isaac_lab_runner.py` | printed SUCCESS with training commented out | prints that setup was checked and training was NOT run; real training comes with Isaac Lab on 6.3 |
| `pipeline/11`, `pipeline/12` | arithmetic posing as world-model evaluation | deleted (git history keeps them) |
| `_sim_runner.py` | wrote `completed.txt` even after a crash; accepted NVIDIA's license silently | `completed.txt` only on clean exit; license flag only when acceptance is recorded |
| twin drives (saschibot, Nori A3) | drives declared on the wrong axis | fixed and checked in a headless run |
| `/api/capabilities` | hardcoded list of 15 tools | read from the live tool registry |

## Phases (AI-assisted days)

1. Truth pass and GPU kicker-outer; Isaac Sim 6.3 venv; first proven headless run. (day 1-2)
2. Worker, bridge and core tools. (days 2-3)
3. Webapp rebuild. (days 3-5)
4. Parallel environments, Isaac Lab training, Replicator, reality gap. (days 5-7)
5. Docs, help, screenshots, mcpb and installer, release. (day 8)

## Progress

| Step | State | Evidence |
|------|-------|----------|
| Design doc | done | this file |
| GPU kicker-outer (tools, API, page, start guard) | see CHANGELOG | tests/test_gpu.py |
| Fake-success paths removed | see CHANGELOG | tests/test_server.py |
| Isaac Sim 6.3 venv | done | `isaacsim` 6.3.0.0 on Python 3.12 in `.venv-isaac312`, Goliath, 2026-12-24 |
| Proven headless physics run | done | tests/test_live_isaac.py, 4 passed in 100 s on the RTX 4090, 2026-12-24: a box falls and rests at 0.250 m; saschibot and Nori A3 stand, hold zero, and reach commanded joints within 0.01 rad and 6 mm |
| Twins and converter match the URDF | done | tests/test_twins.py (CI) and the live run |
| Worker and bridge | done | src/isaac_mcp/session, 32 tools; tests/test_live_session.py on the RTX 4090, 2026-12-26 |
| Twins from pinned sources, Nori v0.2.0 | done | scripts/build_twins.py, tests/test_twins.py, live tests 2026-12-26 |
| Webapp: Live simulation page | done | web_sota/e2e/live.spec.ts with ISAAC_LIVE=1, 2026-12-26 |
| Webapp: other pages, move to `webapp/`, Bun | pending | |
| Parallel environments, training, synthetic data, reality gap | pending | |
