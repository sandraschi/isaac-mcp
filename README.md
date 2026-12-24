# isaac-mcp

**NVIDIA Isaac Sim[^1]/Lab simulation via MCP. GPU-accelerated physics, USD[^2] scenes.**

[![CI](https://github.com/sandraschi/isaac-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/sandraschi/isaac-mcp/actions/workflows/ci.yml)
[![Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![FastMCP](https://img.shields.io/badge/FastMCP-3.4+-blue)](https://github.com/jlowin/fastmcp)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue)](LICENSE)

isaac-mcp bridges NVIDIA Isaac Sim and Isaac Lab with the MCP ecosystem. Load USD scenes, spawn robots and objects, start and stop GPU-accelerated physics, stream state tensors, and control actuators - all through MCP tools. The server manages a scene depot, a job queue, and supports both Isaac Sim GUI and Isaac Lab headless modes.

Built for high-throughput training and evaluation workflows: isaac-mcp can serve as the simulator backend for reinforcement learning rollouts (ros-mcp reward feedback), domain-randomized scene generation, and parallel GPU-accelerated policy evaluation.

> **Honest status (2026-12-24): under reconstruction.** The paragraphs above describe the
> goal, not all of it works today. **Proven on a real RTX 4090 with Isaac Sim 6.3**
> (`tests/test_live_isaac.py`): headless physics, the saschibot and Nori A3 twins standing
> and following joint position targets, the URDF to USD converter, and a clean stop that
> frees the card. The GPU kicker-outer is tested against stand-ins only. **Not there yet:**
> placing models on a stage, cameras and sensors, training, and a live view in the webapp.
> Tools that are not finished say `not_implemented` instead of pretending. Plan and progress:
> [docs/superpowers/specs/2026-12-24-isaac-workbench-design.md](docs/superpowers/specs/2026-12-24-isaac-workbench-design.md).

## Table of Contents

- [Quick Start](#quick-start)
- [Tools](#tools)
- [Architecture](#architecture)
- [Documentation](#documentation)
- [Ports](#ports)
- [Footnotes](#footnotes)

## Quick Start

```powershell
# 1. Clone and enter
git clone https://github.com/sandraschi/isaac-mcp
cd isaac-mcp

# 2. Run the MCP server
uv run python -m isaac_mcp

# 3. Or launch the full web dashboard
.\start.ps1
```

## Tools

| # | Tool | Description |
|---|------|-------------|
| 1 | `sim_status` | Health check - Isaac Sim availability, GPU status, active jobs |
| 2 | `load_scene` | Load a USD scene file into the scene depot |
| 3 | `spawn_model` | Stage a model file beside a depot scene. Does NOT place it on the stage yet (`on_stage: false`) |
| 4 | `start_sim` | Start Isaac Sim on a depot scene (GUI or headless). Refuses with `gpu_busy` when the card is too full, and until NVIDIA's license is accepted |
| 5 | `stop_sim` | Stop physics stepping |
| 6 | `get_state` | Read joint positions and velocities, body poses, and whether the job is still live |
| 7 | `apply_control` | Send joint position targets (radians, metres). Rejects unknown joints and dead jobs |
| 8 | `list_scenes` | List all USD scenes in the depot |
| 9 | `list_jobs` | List active and completed simulation jobs |
| 10 | `agentic_sim_workflow` | Multi-step Isaac workflow via LLM sampling |
| 11 | `natural_language_control` | Control the sim via natural language ("open the gripper") |
| 12 | `analyze_sim_state` | Physics diagnostics - contact forces, torque limits, stability |
| 13 | `analyze_sim_logs` | Parse Isaac Sim / Omniverse logs for GPU errors and warnings |
| 14 | `discover_model` | Search and download USD assets from GitHub |
| 15 | `isaac_shutdown` | Stop active sims and terminate the server (confirmed=true) |
| 16 | `show_sim_status_card` | Prefab card: Isaac/GPU/depot status |
| 17 | `show_scenes_card` | Prefab card: scene depot contents |
| 18 | `show_jobs_card` | Prefab card: active + completed jobs |
| 19 | `convert_urdf_to_usd` | Pure-Python URDF -> simulation-ready OpenUSD (`.usda`) converter with full FK & PhysX/Newton schemas |
| 20 | `run_active_inference` | Runs the standalone Active Inference demo script for `saschibot` or `nori_a3` and returns its log. Not connected to Isaac Sim: no joint targets, no streaming |
| 21 | `isaac_pipeline` | Lists the 10 reference pipeline scripts and model families. `run_stage` only runs the three Active Inference demos; other stages answer `not_run` |
| 22 | `gpu_status` | The graphics card: memory free and used, which programs hold it, loaded Ollama and LM Studio models, and whether Isaac fits |
| 23 | `free_gpu` | Kick-out: unload local LLM models (apps keep running) and end the programs you name. Never ends system processes |

[Full tool reference →](docs/TOOLS.md)

## Architecture

isaac-mcp connects to either a running Isaac Sim GUI instance (via Python bindings) or launches Isaac Lab headless (`isaaclab` Python package). Job isolation is managed per-GPU process with Omniverse Kit subprocesses. USD scenes are cached in `scenes/` and can reference assets from the Omniverse Nucleus server or local depot.

```
MCP Client  ──►  isaac-mcp (FastMCP 3.4)
                        │
              ┌─────────┴──────────┐
              │  Job Scheduler      │
              │  (state machine)    │
              └─────────┬──────────┘
                        │
              ┌─────────▼──────────────┐
              │  Isaac Sim / Lab       │
              │  (Omniverse Kit, GPU)  │
              └────────────────────────┘
```

[Architecture deep-dive →](docs/ISAAC_VS_OTHERS.md)

## Documentation

| Doc | Contents |
|-----|----------|
| `docs/TOOLS.md` | Full reference for all 18 tools with inputs, outputs, examples |
| `docs/SETUP.md` | Installation, NVIDIA driver requirements, Isaac Sim setup, troubleshooting |
| `docs/ONBOARDING.md` | Zero-to-sim guide: wrappee install, env, sanity checklist |
| `docs/CONFIGURATION.md` | Env vars, ports, launcher, interpreter resolution, logging |
| `docs/DEVELOPMENT.md` | Setup, commands, architecture, conventions |
| `docs/TROUBLESHOOTING.md` | Sim/startup/dashboard/CI failure table |
| `docs/ISAAC_VS_OTHERS.md` | Comparison with MuJoCo, Gazebo, and other physics backends |
| `pipeline/README.md` | 10-stage CAD -> OpenUSD -> Isaac Lab (RSL-RL / GR00T N1.5 / Newton) -> ROS 2 -> Active Inference pipeline |
| `docs/gemini_distillations/INDEX.md` | Distilled 17-part robotics & cognitive architecture synthesis |

## Ports

| Port | Service |
|------|---------|
| 11049 | FastAPI backend + MCP HTTP (`/mcp`) |
| 11048 | Vite React frontend (dev, proxies `/api` + `/health` to 11049) |

## Stack

- Backend: Python 3.11+, FastMCP `>=3.4.4,<4`, FastAPI + uvicorn
- Frontend: React 19 + Vite 6 + TailwindCSS 4 + react-router-dom 7
  (+ `@tauri-apps/api` v2 for the desktop shell)
- Desktop: Tauri 2.0 (NSIS, `native/`)
- Local LLM: Ollama (`llama3.2:3b` fallback) for the AI tools

## Environment

Copy `.env.example` to `.env`:

| Variable | Default | Purpose |
|----------|---------|---------|
| `ISAAC_SIM_PATH` | `C:/Program Files/NVIDIA/Isaac Sim` | Isaac Sim install root (auto-detected) |
| `ISAAC_PYTHON` | auto (`.venv-isaac312` first) | Isaac Sim Python 3.12 interpreter |
| `ISAAC_MCP_SCENES_DIR` | `./scenes/` | USD scene depot |
| `ISAAC_MCP_JOBS_DIR` | `./jobs/` | Sim job state/control dirs |

## Claude Desktop config

```json
{
  "mcpServers": {
    "isaac": {
      "command": "uv",
      "args": ["run", "--directory", "D:/Dev/repos/isaac-mcp", "python", "-m", "isaac_mcp"]
    }
  }
}
```

## Footnotes

[^1]: **Isaac Sim** - NVIDIA's robotics simulation platform built on Omniverse. GPU-accelerated physics, ray-tracing rendering, and USD scene graph. [developer.nvidia.com/isaac-sim](https://developer.nvidia.com/isaac-sim)
[^2]: **USD** - Universal Scene Description. Pixar's open 3D scene interchange format, used by Isaac Sim as the native scene format.
