"""OpenUSD URDF Converter, Active Inference Twin Controller, and 10-Stage Pipeline for isaac-mcp.

Bridges `saschibot` (`robotcraft`) and `nori_a3` (Nori Robotics' `nori_description`) directly into
NVIDIA Isaac Sim 4.x/5.x, Isaac Lab (RSL-RL / GR00T N1.5 / Newton-Warp), and closed-loop
Active Inference control.
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from isaac_mcp.urdf_to_usd import UrdfError, convert

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PIPELINE_DIR = REPO_ROOT / "pipeline"

SOTA_MODEL_FAMILIES: dict[str, dict[str, Any]] = {
    "rsl_rl_ppo": {
        "name": "RSL-RL PPO (ETH Zurich / Isaac Lab)",
        "type": "on_policy_rl",
        "num_envs_default": 4096,
        "control_hz": 50,
        "export_formats": ["torchscript_pt", "onnx"],
        "description": "Massively parallel GPU PPO for locomotion & whole-body lift+arm tracking on RTX 4090.",
    },
    "gr00t_n1_5": {
        "name": "NVIDIA Isaac GR00T N1.5",
        "type": "cross_embodiment_vla",
        "hf_repo": "nvidia/GR00T-N1.5-3B",
        "control_hz": 50,
        "embodiments": ["saschibot_bimanual_14dof", "nori_a3_bimanual_19dof"],
        "description": "Dual-system (VLM System 2 + Flow-Matching DiT System 1) foundation model for bimanual + waist/lift robots.",
    },
    "pi0_5_fast": {
        "name": "Physical Intelligence pi0.5 / pi0-FAST (openpi)",
        "type": "flow_matching_autoregressive_vla",
        "hf_repo": "lerobot/pi05_base",
        "control_hz": 50,
        "embodiments": ["saschibot_bimanual_14dof", "nori_a3_bimanual_19dof"],
        "description": "Open-world mobile manipulation VLA with DCT frequency-space action tokenization (5x faster fine-tuning).",
    },
    "smolvla": {
        "name": "Hugging Face SmolVLA (450M LeRobot-native)",
        "type": "lightweight_flow_vla",
        "hf_repo": "lerobot/smolvla_base",
        "control_hz": 50,
        "embodiments": ["saschibot_bimanual_14dof", "nori_a3_bimanual_19dof", "so101_dual"],
        "description": "Compact 450M VLA running asynchronously at >30-50 Hz on consumer GPU or Jetson Orin Nano.",
    },
    "newton_warp": {
        "name": "Newton Physics Engine (NVIDIA Warp + MuJoCo Warp / MJX)",
        "type": "differentiable_gpu_physics",
        "num_envs_default": 4096,
        "control_hz": 50,
        "description": "Open-source GPU physics engine (NVIDIA + DeepMind + Disney Research) for contact-rich bimanual manipulation.",
    },
}

PIPELINE_STAGES: dict[str, dict[str, str]] = {
    "01_cad_to_usd": {
        "script": "01_cad_to_usd_blender.py",
        "role": "Headless Blender CAD (STL/OBJ/STEP) -> clean metric OpenUSD converter",
    },
    "02_usd_mutator": {
        "script": "02_usd_mutator_pxr.py",
        "role": "Pixar USD (pxr) physics, collision, mass & ArticulationRootAPI injector",
    },
    "03_isaac_lab_runner": {
        "script": "03_isaac_lab_runner.py",
        "role": "Isaac Lab ManagerBasedRLEnv + RSL-RL PPO 4096-env trainer (RTX 4090)",
    },
    "04_policy_export": {
        "script": "04_rsl_rl_policy_export.py",
        "role": "Standalone TorchScript (.pt) & ONNX actor + normalizer exporter",
    },
    "05_ros2_bridge": {
        "script": "05_ros2_policy_bridge.py",
        "role": "50 Hz ROS 2 policy bridge node (/cmd_vel + /joint_states -> ros2_control)",
    },
    "06_hardware_watchdog": {
        "script": "06_hardware_watchdog.py",
        "role": "100 Hz safety watchdog (heartbeat timeout, joint clamp, slew limit, E-stop latch)",
    },
    "07_active_inference_supervisor": {
        "script": "07_active_inference_supervisor.py",
        "role": "Karl Friston VFE/EFE supervisory cognitive navigation loop",
    },
    "08_nori_a3_active_inference": {
        "script": "08_nori_a3_active_inference_arm.py",
        "role": "7-DoF Active Inference compliant arm controller for Nori A3",
    },
    "09_saschibot_active_inference": {
        "script": "09_saschibot_active_inference_arm_lift.py",
        "role": "Whole-body telescopic lift + 6-DoF arm Active Inference controller for Saschibot",
    },
    "10_mujoco_closed_loop": {
        "script": "10_mujoco_active_inference_closed_loop.py",
        "role": "Closed-loop MuJoCo 3.x physics verification of Laplace Active Inference on saschirob.xml",
    },
}


def convert_urdf_to_usda(
    urdf_path: str | Path, scene_name: str, scenes_dir: Path
) -> dict[str, Any]:
    """Convert a URDF into a scene with the robot, a floor and a light."""
    src = Path(urdf_path).expanduser().resolve()
    if not src.exists():
        return {"success": False, "error": f"URDF file not found: {src}"}
    out = scenes_dir / f"{scene_name}.usda"
    # Shapes that are files of their own usually lie beside the urdf folder.
    folder = next((d for d in (src.parent.parent / "meshes", src.parent) if d.is_dir()), None)
    try:
        made = convert(src, out, mesh_dir=folder)
    except (UrdfError, ET.ParseError, KeyError, ValueError, OSError) as e:
        return {"success": False, "error": f"Could not convert {src.name}: {e}"}
    return {
        "success": True,
        "name": scene_name,
        "robot_name": made["robot"],
        "path": str(out.resolve()),
        "size_kb": round(out.stat().st_size / 1024, 1),
        "format": ".usda",
        "links": made["links"],
        "joints": made["joints"],
        "motors": made["motors"],
        "followers": made["followers"],
        "mass_kg": made["mass_kg"],
    }


def run_active_inference_twin(
    robot: str = "saschibot",
    task: str = "bimanual_reach",
    cycles: int = 50,
    job_id: str | None = None,
    jobs_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute the Active Inference controller for saschibot or nori_a3 and optionally stream to a running Isaac job."""
    robot_key = robot.strip().lower()
    if robot_key in ("saschibot", "saschirob", "saschibot_sim"):
        script_path = PIPELINE_DIR / "09_saschibot_active_inference_arm_lift.py"
        usd_scene = "saschibot_sim"
    elif robot_key in ("nori", "nori_a3", "nori_a3_sim", "norirobotics"):
        script_path = PIPELINE_DIR / "08_nori_a3_active_inference_arm.py"
        usd_scene = "nori_a3_sim"
    elif robot_key in ("supervisor", "nav", "base"):
        script_path = PIPELINE_DIR / "07_active_inference_supervisor.py"
        usd_scene = "saschibot_sim"
    else:
        return {
            "success": False,
            "error": f"Unknown robot '{robot}'. Choose 'saschibot', 'nori_a3', or 'supervisor'.",
        }

    if not script_path.exists():
        return {"success": False, "error": f"Pipeline script not found: {script_path}"}

    proc = subprocess.run(
        [sys.executable, str(script_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    tail = [line.strip() for line in proc.stdout.splitlines() if line.strip()][-10:]

    # The demo scripts print a log and nothing else: they emit no joint targets. Hardcoded
    # targets used to be returned here (and written to a running job's control.json) as if
    # the controller had computed them. Nothing is invented or streamed any more.
    result: dict[str, Any] = {
        "success": proc.returncode == 0,
        "robot": robot_key,
        "usd_scene": usd_scene,
        "task": task,
        "cycles": cycles,
        "script": str(script_path),
        "returncode": proc.returncode,
        "joint_targets": None,
        "streamed_to_job": False,
        "job_id": job_id or None,
        "not_implemented": (
            "connecting the controller to Isaac Sim: the script ignores task and cycles, "
            "emits no joint targets, and nothing is streamed to a job"
        ),
        "log_tail": tail,
    }
    if proc.returncode != 0:
        err_tail = [line.strip() for line in proc.stderr.splitlines() if line.strip()][-5:]
        result["error"] = f"Demo script exited with {proc.returncode}: " + " | ".join(err_tail)
    return result


def inspect_or_run_pipeline(
    operation: str = "status",
    stage: str = "all",
    robot: str = "saschibot",
    model_family: str = "gr00t_n1_5",
    num_envs: int = 4096,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Inspect or launch the 10-stage CAD -> OpenUSD -> Isaac Lab / Newton -> ROS 2 -> Active Inference pipeline."""
    op = operation.strip().lower()
    if op == "status":
        stages_info = []
        for key, meta in PIPELINE_STAGES.items():
            p = PIPELINE_DIR / meta["script"]
            stages_info.append(
                {
                    "stage": key,
                    "script": meta["script"],
                    "exists": p.exists(),
                    "role": meta["role"],
                }
            )
        return {
            "success": True,
            "pipeline_dir": str(PIPELINE_DIR),
            "stages": stages_info,
            "sota_model_families": SOTA_MODEL_FAMILIES,
            "twin_robots": ["saschibot", "nori_a3"],
        }

    if op == "list_models":
        return {
            "success": True,
            "models": SOTA_MODEL_FAMILIES,
        }

    if op == "run_stage":
        if stage not in PIPELINE_STAGES:
            return {
                "success": False,
                "error": f"Unknown stage '{stage}'. Valid stages: {list(PIPELINE_STAGES.keys())}",
            }
        script = PIPELINE_DIR / PIPELINE_STAGES[stage]["script"]
        if dry_run:
            return {
                "success": True,
                "dry_run": True,
                "stage": stage,
                "robot": robot,
                "model_family": model_family,
                "num_envs": num_envs,
                "command": [sys.executable, str(script)],
            }
        if stage in (
            "07_active_inference_supervisor",
            "08_nori_a3_active_inference",
            "09_saschibot_active_inference",
        ):
            proc = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return {
                "success": proc.returncode == 0,
                "stage": stage,
                "returncode": proc.returncode,
                "output_tail": proc.stdout.splitlines()[-12:],
            }
        # Not run: these stages need Blender, Isaac Lab or ROS 2, which this server does
        # not launch yet. Reporting success here would claim work that did not happen.
        return {
            "success": False,
            "status": "not_run",
            "stage": stage,
            "error": (
                f"Stage '{stage}' was NOT run: it needs an external runtime "
                "(Blender / Isaac Lab / ROS 2) that isaac-mcp does not launch yet."
            ),
            "not_implemented": "launching this stage from the server",
            "command": [sys.executable, str(script)],
        }

    return {
        "success": False,
        "error": f"Unknown operation '{operation}'. Choose 'status', 'list_models', or 'run_stage'.",
    }
