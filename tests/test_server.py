"""Tests for isaac-mcp server tools."""

from pathlib import Path
from typing import Any

import pytest

from isaac_mcp.server import (
    list_jobs,
    list_scenes,
    sim_status,
)


@pytest.fixture
def empty_depot(tmp_path: Path) -> Any:
    """Patch SCENES_DIR and JOBS_DIR to temp dirs."""
    import isaac_mcp.server as srv

    original_scenes = srv.SCENES_DIR
    original_jobs = srv.JOBS_DIR
    original_depot = srv.DEPOT_FILE

    srv.SCENES_DIR = tmp_path / "scenes"
    srv.JOBS_DIR = tmp_path / "jobs"
    srv.DEPOT_FILE = srv.SCENES_DIR / ".depot" / "registry.json"
    srv.SCENES_DIR.mkdir(parents=True, exist_ok=True)
    srv.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    srv.DEPOT_FILE.parent.mkdir(parents=True, exist_ok=True)

    srv._save_depot({})

    yield

    srv.SCENES_DIR = original_scenes
    srv.JOBS_DIR = original_jobs
    srv.DEPOT_FILE = original_depot


class TestSimStatus:
    def test_sim_status_returns_dict(self):
        result = sim_status()
        assert isinstance(result, dict)
        assert "isaac_available" in result

    def test_sim_status_keys(self):
        result = sim_status()
        expected_keys = {
            "isaac_available",
            "isaac_version",
            "isaac_python",
            "gpus",
            "scenes_dir_exists",
            "scenes_in_depot",
            "active_jobs",
            "jobs_dir_exists",
        }
        assert expected_keys.issubset(result.keys())


class TestListScenes:
    def test_list_scenes_empty(self, empty_depot):
        result = list_scenes()
        assert result["success"] is True
        assert result["count"] == 0
        assert isinstance(result["scenes"], dict)

    def test_list_scenes_success(self, empty_depot):
        result = list_scenes()
        assert result["success"] is True


class TestListJobs:
    def test_list_jobs_empty(self, empty_depot):
        result = list_jobs()
        assert result["success"] is True
        assert result["total"] == 0
        assert isinstance(result["active"], list)
        assert isinstance(result["completed"], list)


class TestLoadScene:
    def test_load_scene_file_not_found(self, empty_depot):
        from isaac_mcp.server import load_scene

        result = load_scene(uri="/nonexistent/file.usd", name="test_scene")
        assert result["success"] is False
        assert "error" in result

    def test_load_scene_success(self, empty_depot, tmp_path):
        from isaac_mcp.server import list_scenes, load_scene

        scene_file = tmp_path / "test.usd"
        scene_file.write_text("#usda 1.0\n()")
        result = load_scene(uri=str(scene_file), name="test_scene")
        assert result["success"] is True
        assert result["name"] == "test_scene"

        scenes = list_scenes()
        assert scenes["count"] == 1
        assert "test_scene" in scenes["scenes"]


class TestSpawnModel:
    def test_spawn_model_no_scene(self, empty_depot):
        from isaac_mcp.server import spawn_model

        result = spawn_model(uri="http://example.com/model.usd", name="bot")
        assert result["success"] is False


class TestStartStopSim:
    def test_start_sim_no_such_scene(self, empty_depot):
        from isaac_mcp.server import start_sim

        result = start_sim(scene_name="nonexistent", headless=True)
        assert result["success"] is False
        assert "error" in result

    def test_stop_sim_unknown_job(self, empty_depot):
        from isaac_mcp.server import stop_sim

        result = stop_sim(job_id="bad_job_id")
        assert result["success"] is False


class TestApplyControl:
    def test_apply_control_unknown_job(self, empty_depot):
        from isaac_mcp.server import apply_control

        result = apply_control(job_id="bad_job_id", ctrl={"joint1": 0.5})
        assert result["success"] is False


class TestGetState:
    def test_get_state_unknown_job(self, empty_depot):
        from isaac_mcp.server import get_state

        result = get_state(job_id="bad_job_id")
        assert result["success"] is False


class TestAiTools:
    @pytest.mark.asyncio
    async def test_agentic_workflow_ollama_fallback(self, empty_depot, monkeypatch):
        # Hermetic: force the Ollama fallback to fail regardless of whether a
        # real Ollama is running on this machine (it is on Goliath).
        import httpx

        from isaac_mcp.server import agentic_sim_workflow

        def _refuse(*args, **kwargs):
            raise httpx.ConnectError("test hermetic: no llm available")

        monkeypatch.setattr(httpx, "post", _refuse)
        result = await agentic_sim_workflow(goal="test", ctx=None)
        assert result["success"] is False
        assert "message" in result

    @pytest.mark.asyncio
    async def test_discover_model_no_llm(self, empty_depot):
        from isaac_mcp.server import discover_model

        result = await discover_model(description="test", ctx=None)
        assert "success" in result

    @pytest.mark.asyncio
    async def test_nl_control_unknown_job(self, empty_depot, monkeypatch):
        # Hermetic like test_agentic_workflow_ollama_fallback: a live Ollama
        # answers nondeterministically (sometimes valid JSON -> success True),
        # so refuse the fallback and assert the deterministic failure path.
        import httpx

        from isaac_mcp.server import natural_language_control

        def _refuse(*args, **kwargs):
            raise httpx.ConnectError("test hermetic: no llm available")

        monkeypatch.setattr(httpx, "post", _refuse)
        result = await natural_language_control(prompt="test", job_id="bad_id", ctx=None)
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_analyze_state_unknown_job(self, empty_depot):
        from isaac_mcp.server import analyze_sim_state

        result = await analyze_sim_state(job_id="bad_id", ctx=None)
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_analyze_logs_unknown_job(self, empty_depot):
        from isaac_mcp.server import analyze_sim_logs

        result = await analyze_sim_logs(job_id="bad_id", ctx=None)
        assert result["success"] is True  # No errors = success


class TestRoboticsPipelineTools:
    def test_convert_urdf_to_usd_success(self, empty_depot, tmp_path):
        from isaac_mcp.server import convert_urdf_to_usd, list_scenes

        urdf_file = tmp_path / "mini_bot.urdf"
        urdf_file.write_text(
            '<robot name="mini_bot">'
            '<link name="base_link"><inertial><mass value="1.0"/></inertial></link>'
            '<link name="arm_link"><inertial><mass value="0.5"/></inertial></link>'
            '<joint name="j1" type="revolute">'
            '<parent link="base_link"/><child link="arm_link"/>'
            '<origin xyz="0 0 0.2"/><axis xyz="0 0 1"/>'
            "</joint></robot>",
            encoding="utf-8",
        )
        res = convert_urdf_to_usd(urdf_path=str(urdf_file), name="mini_bot_sim")
        assert res["success"] is True
        assert res["links"] == 2
        assert res["joints"] == 1
        scenes = list_scenes()
        assert "mini_bot_sim" in scenes["scenes"]

    def test_isaac_pipeline_status_and_models(self):
        from isaac_mcp.server import isaac_pipeline

        status = isaac_pipeline(operation="status")
        assert status["success"] is True
        assert len(status["stages"]) == 10
        assert "gr00t_n1_5" in status["sota_model_families"]
        assert "pi0_5_fast" in status["sota_model_families"]
        assert "smolvla" in status["sota_model_families"]
        assert "newton_warp" in status["sota_model_families"]

    def test_run_active_inference_saschibot_and_nori(self, empty_depot):
        from isaac_mcp.server import run_active_inference

        res_s = run_active_inference(robot="saschibot", task="bimanual_reach", cycles=10)
        assert res_s["success"] is True
        assert res_s["usd_scene"] == "saschibot_sim"
        assert res_s["log_tail"], "the demo script's real output is returned"

        res_n = run_active_inference(robot="nori_a3", task="countertop_grasp", cycles=10)
        assert res_n["success"] is True
        assert res_n["usd_scene"] == "nori_a3_sim"


class TestNoFakeSuccess:
    """The truth pass: tools must not claim work they did not do."""

    def test_active_inference_invents_no_joint_targets(self, empty_depot):
        import isaac_mcp.server as srv

        job_dir = srv.JOBS_DIR / "livejob1"
        job_dir.mkdir(parents=True)
        res = srv.run_active_inference(robot="saschibot", job_id="livejob1")
        assert res["joint_targets"] is None
        assert res["streamed_to_job"] is False
        assert "not_implemented" in res
        # Hardcoded targets used to be written into a running job's control file.
        assert not (job_dir / "control.json").exists()

    def test_spawn_model_says_it_is_not_on_stage(self, empty_depot, tmp_path):
        from isaac_mcp.server import load_scene, spawn_model

        scene_file = tmp_path / "room.usda"
        scene_file.write_text("#usda 1.0\n()")
        model_file = tmp_path / "arm.usda"
        model_file.write_text("#usda 1.0\n()")
        load_scene(uri=str(scene_file), name="room")

        res = spawn_model(uri=str(model_file), name="arm", scene="room")
        assert res["success"] is True
        assert res["staged"] is True
        assert res["on_stage"] is False
        assert "not_implemented" in res
        assert "NOT on the stage" in res["message"]

    def test_pipeline_stage_that_was_not_run_is_not_a_success(self):
        from isaac_mcp.server import isaac_pipeline

        res = isaac_pipeline(operation="run_stage", stage="03_isaac_lab_runner", dry_run=False)
        assert res["success"] is False
        assert res["status"] == "not_run"
        assert "NOT run" in res["error"]

    def test_fake_world_model_stages_are_gone(self):
        from isaac_mcp.robotics_pipeline import PIPELINE_DIR, PIPELINE_STAGES

        assert not list(PIPELINE_DIR.glob("11_*")) and not list(PIPELINE_DIR.glob("12_*"))
        assert not any(k.startswith(("11_", "12_")) for k in PIPELINE_STAGES)

    def test_lab_runner_script_no_longer_prints_success(self):
        from isaac_mcp.robotics_pipeline import PIPELINE_DIR

        text = (PIPELINE_DIR / "03_isaac_lab_runner.py").read_text(encoding="utf-8")
        assert "[SUCCESS]" not in text
        assert "[NOT RUN]" in text

    def test_runner_marks_completed_only_on_clean_exit(self):
        import ast
        from pathlib import Path as _Path

        import isaac_mcp

        source = (_Path(isaac_mcp.__file__).parent / "_sim_runner.py").read_text(encoding="utf-8")
        tries = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Try) and n.finalbody]
        outer = max(tries, key=lambda n: n.end_lineno - n.lineno)
        assert "completed.txt" in ast.unparse(outer.orelse)
        assert "completed.txt" not in "".join(ast.unparse(s) for s in outer.finalbody)

    def test_start_refused_until_license_is_accepted(self, empty_depot, tmp_path, monkeypatch):
        import isaac_mcp.server as srv
        from isaac_mcp import gpu

        scene_file = tmp_path / "room.usda"
        scene_file.write_text("#usda 1.0\n()")
        srv.load_scene(uri=str(scene_file), name="room")
        monkeypatch.setattr(gpu, "guard", lambda min_free_mib: None)
        monkeypatch.setattr(srv, "_find_isaac_python", lambda: tmp_path / "python.exe")
        monkeypatch.setattr(srv, "_eula_accepted", lambda: False)

        res = srv.start_sim(scene_name="room")
        assert res["success"] is False
        assert res["error_type"] == "license_not_accepted"
        assert not any(srv.JOBS_DIR.iterdir()), "no job may be created"


class TestControlIsHonest:
    """apply_control used to answer "applied" for dead jobs and joints that do not exist."""

    @pytest.fixture
    def job(self, empty_depot):
        import json

        import isaac_mcp.server as srv

        job_dir = srv.JOBS_DIR / "job12345"
        job_dir.mkdir()
        (job_dir / "metadata.json").write_text(json.dumps({"actuator_names": ["elbow", "wrist"]}))
        (job_dir / "state.json").write_text(json.dumps({"time": 1.0}))
        return job_dir

    def test_known_joints_are_sent(self, job):
        import json

        from isaac_mcp.server import apply_control

        res = apply_control(job.name, {"elbow": 0.5})
        assert res["success"] is True and res["sent"] == {"elbow": 0.5}
        assert json.loads((job / "control.json").read_text()) == {"elbow": 0.5}

    def test_unknown_joint_sends_nothing(self, job):
        from isaac_mcp.server import apply_control

        res = apply_control(job.name, {"elbow": 0.5, "tail": 1.0})
        assert res["success"] is False and res["unknown_joints"] == ["tail"]
        assert not (job / "control.json").exists()

    def test_dead_job_is_reported_as_dead(self, job):
        import os
        import time

        from isaac_mcp.server import apply_control, get_state, stop_sim

        old = time.time() - 60
        os.utime(job / "state.json", (old, old))
        assert apply_control(job.name, {"elbow": 0.5})["success"] is False
        state = get_state(job.name)
        assert state["live"] is False and "NOT running" in state["message"]
        stopped = stop_sim(job.name)
        assert stopped["stopped"] is True and stopped["completed"] is False
        assert "was not running" in stopped["message"]
