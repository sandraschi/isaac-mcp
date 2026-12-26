# Changelog

## [Unreleased] - 2026-12-26 (rebuild, slice 2: the live session)

### Added
- A long-lived Isaac session: boots once, then opens another scene in under a second.
  32 tools for the session, the stage, robots, the camera and recordings.
- NVIDIA's online library: browse it and add its robots to a running scene.
- Rendered pictures and distance pictures, also while the simulation is paused.
- Webapp page "Live simulation": live view to turn with the mouse, joint sliders, drive
  pad, things to drop, the library, the stage tree, gravity, recording, a red stop button.
- The session ends itself after 30 unused minutes, so it never blocks the GPU overnight.
- tests/test_live_session.py (real Isaac, opt-in) and tests/test_session.py (CI).

### Fixed
- The robot twins lurched at the start: they are drawn in a pose, but every motor aimed at
  zero. Each joint now starts at, and holds, the angle its drawing implies.
- Fixed casters held both robots like brakes. They now slide; saschibot drives.
- The one-shot runner sent all other joints to zero with the first command.
- `gpu_status` claimed there was nothing to unload while Ollama was still loading a model.

- Stopping could answer "nothing was running" beside a live Isaac when Windows was slow to
  answer. Not knowing now counts as running, for the session and for one-shot jobs.

- A new stage was black whenever the stage before it had a live camera.
- A robot's "base" was the middle of its joint tree (Nori: 0.68 m up in the lift column).
  It is now the body everything hangs from, and prim_move sets a running robot on its wheels.
- With somebody watching, everything ran at 0.57 of real speed. Physics now takes extra
  steps without drawing: 1.00 at 32 pictures a second with the robot at rest.

- A driving robot ran in slow motion while watched, because every pose went through the stage.
  Now 0.97 to 1.00 at 10 to 18 pictures a second, depending on what else the machine does.

### Changed: the robot twins
- Both twins are generated from pinned sources by scripts/build_twins.py, and CI compares.
- Nori A3 follows Nori Robotics' v0.2.0 of 1 December 2026, the November hardware: new arm
  lengths, shoulders, casters and sensor mounts, weighed masses (22.9 kg, was 18.3), centres
  of mass and inertia from CAD, and her real shapes instead of boxes.
- Saschibot follows robotcraft: wheels 17 cm further forward, casters 1.5 to 1.8 cm moved.
- Linked joints are linked: saschibot's third lift stage, Nori's middle stage and her second
  gripper fingers follow their partner and refuse commands of their own.
- The URDF converter no longer drops centres of mass, inertia and linked joints, or draws a
  5 cm cube for a shape it cannot find.

### Known
- Saschibot has no centres of mass and only placeholder motor strengths in its source.
- Isaac's own update froze once and never came back; 24 further rounds could not repeat it.
  A watchdog now logs where after a minute and frees the GPU after five.

## [Unreleased] - 2026-12-24 (rebuild, slice 1b: first proven simulation on Isaac Sim 6.3)

### Added
- tests/test_live_isaac.py: real headless runs through the tools (opt-in, `ISAAC_LIVE=1`).
- tests/test_twins.py: twins and converter output are compared with the URDF in CI.
- scenes/drop_test.usda, a robot-free physics check.
- `get_state` has body poses, the commanded targets, and `live` with the state's age.

### Fixed
- Reading a running job's state could crash the simulation on Windows (the dashboard's
  polling was enough). The runner now retries, and skips a write if it must.
- Isaac hung after finishing and kept its GPU memory. It now exits for certain.
- `stop_sim` killed the process at once and always claimed success. It now lets Isaac
  finish, forces it only after 30 s, reports which it was, and works after a server restart.
- Robot motors did nothing: the twins named their drives X, Y and Z, which PhysX ignores.
- Joint axes with a minus sign were reversed (Nori's wrist rolls, one finger of each
  saschibot gripper).
- 15 Nori frames without a mass in the URDF weighed an invented 0.25 kg each.
- Overlapping proxy boxes shoved the arms to their limits: self-collision is off in the
  twins and converted robots. Limbs can therefore pass through each other.
- `convert_urdf_to_usd` dropped joint limits, effort and motors, so results were rag dolls.
- `apply_control` answered "applied" for dead jobs and made-up joints. It now refuses, and
  otherwise says `sent`. Other joints keep their target instead of sagging per command.
- Install instructions said Isaac Sim 5.1; they now say 6.3 on Python 3.12.

### Our own numbers, not the robots'
- Lift drives are 20000 N/m and 2000 Ns/m with 150 N, because the URDF values cannot carry
  the arms (saschibot 100 N, Nori 1 N). Joint drive gains are ours too: URDF has none.

## [Unreleased] - 2026-12-24 (rebuild, slice 1: truth pass and GPU kicker-outer)

Plan and progress: docs/superpowers/specs/2026-12-24-isaac-workbench-design.md

### Added
- GPU kicker-outer. Tools `gpu_status` and `free_gpu`: who holds the card, which
  Ollama and LM Studio models are loaded, unload them (the apps keep running) and end
  only the programs named. System processes, Ollama, LM Studio and this server's own
  Isaac processes are never ended.
- Start guard: `start_sim(min_free_mib=8000)` refuses to launch into a full card and
  answers with `error_type: gpu_busy` and the holders, instead of crashing Isaac.
- REST `GET /api/gpu`, `GET /api/gpu/card`, `POST /api/gpu/free`.
- Webapp: GPU page (memory bar, verdict, loaded models, programs with checkboxes,
  confirmation before anything is closed) and a GPU chip in the sidebar.
- Simulations page now shows why a start was refused (it used to fail silently).
- License gate: Isaac is started only after NVIDIA's license was accepted and
  recorded (`.isaac-eula-accepted` or `ISAAC_MCP_EULA_ACCEPTED=1`).
- `.venv-isaac312` (Python 3.12, Isaac Sim 6.x) is found before the old 5.1 venv.
- tests/test_gpu.py, TestNoFakeSuccess in tests/test_server.py, and the Playwright
  spec web_sota/e2e/gpu.spec.ts (which intercepts the kick-out call, so it can never
  close anything on the machine it runs on).

### Fixed (things that claimed work they did not do)
- `run_active_inference` returned hardcoded joint targets as if computed and wrote
  them into a running job. It now returns the demo script's real log, no targets,
  and streams nothing.
- `spawn_model` said "spawned" after copying a file. It now says `staged`,
  `on_stage: false`.
- `isaac_pipeline(run_stage)` reported success for stages it never ran. Now
  `success: false`, `status: not_run`.
- `pipeline/03_isaac_lab_runner.py` printed SUCCESS with training commented out.
- `_sim_runner.py` wrote `completed.txt` after a crash and accepted NVIDIA's license
  silently on every run.
- `/api/capabilities` had a hardcoded list of 15 tools; it now reads the registry.
- The webapp could not render at all: `App.tsx` used the Apps page without importing it.
- The dev backend reloaded without end while a venv was being installed (it watched
  the whole repo).

### Removed
- `pipeline/11_genie4_world_model_evaluator.py` and
  `pipeline/12_cosmos_world_foundation_runner.py`: arithmetic posing as world-model
  evaluation, calling no model.

### Not done yet (honest)
- Placing models on a stage, live session control and everything else in the design
  doc's later phases.

## [Unreleased] - 2026-10-04 (deferred pass)

### Added
- Dialogic returns ({success, message}) on all tools via _ok/_fail; isaac-mcp
  logger + logger.exception on sampling fallbacks
- @mcp.resource isaac://depot, @mcp.prompt sim_quickstart; Prefab cards
  (show_sim_status_card/scenes/jobs, app=True, prefab-ui dep, live-probed)
- BUG-038 lifespan wiring (live uvicorn + fastmcp.Client list_tools proof)
- REST GET /api/fleet/apps; pages Inbox/Tools/Skills/Chat/Apps; Dashboard
  onboarding cue; docs trio (CONFIGURATION/DEVELOPMENT/TROUBLESHOOTING) +
  ONBOARDING.md; TOOLS.md synced to 18 tools
- Zustand LLM store; provider cards (Ollama/LM Studio) + GPU opportunity banner
- useZoom (Ctrl+scroll, Ctrl+0), Ctrl+K tools jump, backend-status listen+poll
- Leporello lists, error/empty/loading states, testids, dark Help, font contrast
- Skill channels (.opencode/.agents); single npm lockfile; coverage gate 47%

## [Unreleased] - 2026-10-04 (assfix)

### Added
- REST: POST /api/shutdown (orderly exit), POST /api/scenes/load,
  POST /api/jobs/start + /api/jobs/{id}/stop (Simulations/Models buttons work),
  GET /api/skills (reads skills/*/SKILL.md), GET /api/v1/diagnostics,
  GET /api/llm/discover|models|onboarding (providers shape unchanged)
- skills/isaac/SKILL.md, llms-full.txt (+ llms.txt link), glama.json (15 tools),
  .env.example, .cursorrules/.windsurfrules, copilot-instructions,
  .claude-plugin/plugin.json + hooks/hooks.json, .gitattributes (eol=lf)
- CI: push/PR triggers, ruff-format + pyright + pytest + biome/tsc web gates,
  node 22; justfile fmt + build-native + real bootstrap; web check + biome:ci
  scripts; @tauri-apps/api dep; pytest coverage gate (--cov-fail-under=40)
- Dashboard hero with quick-start; fixed README ports table (was swapped)

### Fixed
- CRITICAL: CORS allow_origins ["*"] -> explicit origins + LAN/Tailscale regex
- tauri.conf.json frontendDist (web_sota/dist) + CSP ports; backend.rs log strings
- cua-nsis-config.json ports/paths; mcpb pack now wipe+recopies src/; .mcpbignore
- ruff format; T20 print-ban + per-file-ignores; FastAPI Query regex= deprecations
- Hermetic nl_control test (was Ollama-flaky); biome clean (button types, dep
  arrays, svg titles, stable chat keys); Help TROUBLES key
- .gitignore: reports/, .env, *.mcpb, *.bak-*, native/target/, native/gen/

## [Unreleased] - 2026-09-02

### Added
- Registered the real Nori A3 URDF (`norirobotics-mcp/models/nori_description/urdf/
  nori.expanded.absolute.urdf` - vendored from Nori Robotics' own `nori_description` repo,
  expanded from xacro with absolute mesh paths) as `nori_a3` in the scene depot via
  `load_scene`. Not yet loaded/rendered in Isaac Sim itself - no GPU-equipped Isaac install
  was available to verify against this pass; the file is real and staged, verified loading
  correctly in MuJoCo (see `robotics-mcp`/`mujoco-mcp` CHANGELOGs), not yet Isaac-verified.

## 0.2.0-alpha (2026-06-11)

- Initial release: 14 MCP tools (9 sim + 5 AI)
- Sim tools: sim_status, load_scene, start_sim, stop_sim, get_state, spawn_model, apply_control, list_scenes, list_jobs
- AI tools: agentic_sim_workflow, natural_language_control, analyze_sim_state, analyze_sim_logs, discover_model
- Scene depot: USD management with .depot/registry.json
- Isaac Sim auto-detection (bundle python.sh discovery)
- Web dashboard: Vite + React at 11048 with  overview, scene browser, LLM chat
- docs/ISAAC_VS_OTHERS.md - comparison with MuJoCo, Gazebo, PyBullet
- PRD.md, CHANGELOG.md, AGENTS.md, CLAUDE.md
- Fleet-standard port registration (11048/11049)
- llms.txt for Claude Desktop discovery
- start.ps1, start.bat, justfile, pyproject.toml
- GitHub CI with ruff lint + pytest on push/PR
