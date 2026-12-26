# isaac-mcp Tool Reference

21 tools: 10 simulation lifecycle + 3 robotics pipeline / Active Inference tools + 5 AI workflow assistants + 3 Prefab cards.

**Note:** All tools require NVIDIA Isaac Sim to be installed (see SETUP.md). The server auto-detects Isaac Sim's Python interpreter.

---

## Sim Tools (1-9)

### sim_status

**Description:** Health check — probes Isaac Sim availability (`omni.isaac.core` import), GPU info via `nvidia-smi`, depot state, and active jobs.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| — | — | — | No parameters |

**Output:**
```json
{
  "isaac_available": true,
  "isaac_version": "6.3.0.0",
  "isaac_python": "C:/Program Files/NVIDIA/Isaac Sim/python.bat",
  "gpus": ["NVIDIA RTX 4090, 24564 MiB, 545.84"],
  "scenes_dir_exists": true,
  "scenes_in_depot": 2,
  "active_jobs": 1,
  "jobs_dir_exists": true
}
```

**Examples:**
```python
await sim_status()
```

**State machine effect:** None — read-only. No formal state machine; jobs tracked via process poll.

---

### load_scene

**Description:** Download a USD/URDF scene file from a URL or copy from a local path into the scene depot. Supports `.usd`, `.usda`, `.usdc`, `.urdf`, `.sdf`, `.stl`, `.step`.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| uri | str | Yes | Local path or http(s) URL to scene file |
| name | str | Yes | Friendly name for the depot |

**Output:**
```json
{"success": true, "name": "warehouse", "path": "D:/.../scenes/warehouse.usd", "size_kb": 4500.5, "format": ".usd"}
```

**Examples:**
```python
await load_scene(uri="https://raw.githubusercontent.com/NVIDIA-Omniverse/IsaacSim-assets/main/usd/warehouse.usd", name="warehouse")
await load_scene(uri="C:/scenes/my_robot.urdf", name="my_robot")
```

---

### spawn_model

**Description:** Spawn a USD/URDF model into an existing scene's models subdirectory.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| uri | str | Yes | Path or URL to model file |
| name | str | Yes | Friendly name for the model |
| scene | str | No | Target scene name (default: first scene in depot) |

**Output:**
```json
{"success": true, "name": "panda", "scene": "warehouse", "path": "D:/.../scenes/warehouse/models/panda.usd", "format": ".usd"}
```

**Examples:**
```python
await spawn_model(uri="https://raw.githubusercontent.com/.../franka_panda.usd", name="panda", scene="warehouse")
```

---

### start_sim

**Description:** Launch Isaac Sim as a background subprocess using the detected Isaac Sim Python interpreter. First launch pulls extensions and can take 10+ minutes.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| scene_name | str | Yes | Name from load_scene / list_scenes |
| headless | bool | No | Run without GUI viewer (default: True) |

**Output:**
```json
{"success": true, "job_id": "a1b2c3d4", "scene_name": "warehouse", "headless": true, "scene_loaded": false, "note": "Isaac still starting (first launch pulls extensions, 10+ min)..."}
```

**Examples:**
```python
await start_sim(scene_name="warehouse", headless=True)
await start_sim(scene_name="warehouse", headless=False)
```

---

### stop_sim

**Description:** Stop a running Isaac Sim simulation by job ID. Writes stop.signal and terminates the process.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| job_id | str | Yes | Job ID from start_sim |

**Output:**
```json
{"success": true, "job_id": "a1b2c3d4", "stopped": true, "completed": false}
```

**Examples:**
```python
await stop_sim(job_id="a1b2c3d4")
```

---

### get_state

**Description:** Read current simulation state — joint positions, velocities, sensor data, and simulation time from state.json.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| job_id | str | Yes | Job ID from start_sim |

**Output:**
```json
{"success": true, "job_id": "a1b2c3d4", "qpos": [0.0, ...], "qvel": [0.0, ...], "time": 1.234, "sensors": {...}}
```

**Examples:**
```python
await get_state(job_id="a1b2c3d4")
```

---

### apply_control

**Description:** Apply control signals (joint torques, positions, velocities) by writing to the job's control.json.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| job_id | str | Yes | Target simulation job ID |
| ctrl | dict | Yes | Dict of actuator name/index to float values |

**Output:**
```json
{"success": true, "job_id": "a1b2c3d4", "sent": {"shoulder_joint": 0.5, "elbow_joint": -0.3}, "unknown_joints": []}
```

**Examples:**
```python
await apply_control(job_id="a1b2c3d4", ctrl={"shoulder_joint": 0.5, "elbow_joint": -0.3})
```

---

### list_scenes

**Description:** List all loaded scenes in the depot with metadata.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| — | — | — | No parameters |

**Output:**
```json
{"success": true, "scenes": {"warehouse": {"uri": "...", "path": "...", "size_kb": 4500.5, "format": ".usd"}}, "count": 2}
```

**Examples:**
```python
await list_scenes()
```

---

### list_jobs

**Description:** List active and completed simulation jobs.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| — | — | — | No parameters |

**Output:**
```json
{"success": true, "active": [{"job_id": "a1b2c3d4", "scene_name": "warehouse", "running": true}], "completed": [...], "total": 3}
```

**Examples:**
```python
await list_jobs()
```

---

## AI Workflow Tools (10-14)

### agentic_sim_workflow

**Description:** Uses the host LLM to plan and execute a multi-step Isaac Sim workflow. Falls back to Ollama.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| goal | str | Yes | Natural language goal |
| ctx | Context | Yes | FastMCP context (injected automatically) |

**Output:**
```json
{"success": true, "message": "Workflow completed.", "plan_and_result": "...", "sampling_used": true}
```

**Examples:**
```python
await agentic_sim_workflow(goal="Load the Franka Panda URDF and start a sim")
await agentic_sim_workflow(goal="Start a sim, apply torques, then check the state")
```

---

### natural_language_control

**Description:** Convert a natural language command to actuator values for a running Isaac Sim.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| prompt | str | Yes | Natural language command |
| job_id | str | Yes | Active sim job ID |
| ctx | Context | Yes | FastMCP context (injected automatically) |

**Output:**
```json
{"success": true, "message": "Generated 3 actuator commands.", "controls": {"shoulder_joint": 0.5}, "source": "sampling"}
```

**Examples:**
```python
await natural_language_control(prompt="bend the right arm 30 degrees", job_id="a1b2c3d4")
await natural_language_control(prompt="stand up straight", job_id="a1b2c3d4")
```

---

### analyze_sim_state

**Description:** Reads sim state and produces a natural-language analysis of robot behaviour.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| job_id | str | Yes | Sim job ID |
| ctx | Context | Yes | FastMCP context (injected automatically) |

**Output:**
```json
{"success": true, "message": "State analyzed.", "analysis": "The robot is standing upright...", "sampling_used": true}
```

**Examples:**
```python
await analyze_sim_state(job_id="a1b2c3d4")
```

---

### analyze_sim_logs

**Description:** Reads the sim runner log and error.txt, then asks the LLM for root-cause analysis.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| job_id | str | Yes | Sim job ID |
| ctx | Context | Yes | FastMCP context (injected automatically) |

**Output:**
```json
{"success": true, "message": "Logs analyzed.", "analysis": "...", "sampling_used": true}
```

**Examples:**
```python
await analyze_sim_logs(job_id="a1b2c3d4")
```

---

### discover_model

**Description:** Generate candidate GitHub raw URLs for USD/URDF/SDF robot models, download and load valid ones into the depot.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| description | str | Yes | Model description |
| ctx | Context | Yes | FastMCP context (injected automatically) |

**Output:**
```json
{"success": true, "message": "Loaded 2/4 models.", "models_loaded": [{"url": "...", "name": "franka", ...}], "urls_tried": [...]}
```

**Examples:**
```python
await discover_model(description="Franka Panda robot URDF")
await discover_model(description="Boston Dynamics Spot USD model")
```

---

### isaac_shutdown

**Description:** Stop active sims, then terminate the server. Refuses without `confirmed=true`.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| confirmed | bool | Yes | Must be `true` |

**Output:**
```json
{"success": true, "stopped_jobs": ["a1b2c3d4"], "message": "isaac-mcp server terminating."}
```

**Examples:**
```python
isaac_shutdown(confirmed=True)
```

---

## Prefab Cards (16-18, `app=True`)

Rich in-chat cards for Prefab-capable MCP clients, registered from
`src/isaac_mcp/prefab_cards.py` (requires the `prefab-ui` dependency).

| # | Tool | Shows |
|---|------|-------|
| 16 | `show_sim_status_card` | Isaac availability, version, GPUs, depot/job counts |
| 17 | `show_scenes_card` | Depot scenes with format/size badges |
| 18 | `show_jobs_card` | Active + completed jobs |

## Resource & Prompt

- `isaac://depot` (resource) — scene depot registry snapshot (JSON).
- `sim_quickstart(goal)` (prompt) — load → start → control → stop starter text.

---

## Robotics Pipeline & Active Inference Tools (19-21)

### convert_urdf_to_usd

**Description:** Pure-Python URDF to OpenUSD (`.usda`) converter computing full rest-pose Forward Kinematics (`xformOp:translate`, `xformOp:orient`), `PhysicsArticulationRootAPI`, `PhysicsRigidBodyAPI`, `PhysicsMassAPI`, `PhysicsCollisionAPI`, and `PhysicsDriveAPI` (`stiffness`/`damping`), automatically registering the resulting stage in `scenes/.depot/registry.json`.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| urdf_path | str | Yes | Local path to `.urdf` file (e.g. `saschirob.urdf` or `nori_a3.urdf`) |
| name | str | Yes | Friendly scene name for the depot |

**Examples:**
```python
convert_urdf_to_usd("D:/Dev/repos/rust-saschirob-mcp/models/saschirob.urdf", "saschibot_sim")
convert_urdf_to_usd("D:/Dev/repos/norirobotics-mcp/assets/nori_description/urdf/nori_a3.urdf", "nori_a3_sim")
```

---

### run_active_inference

**Description:** Runs Laplace Active Inference (Variational Free Energy minimization) on `saschibot` (`saschibot_sim`), `nori_a3` (`nori_a3_sim`), or `supervisor`, and optionally streams `joint_targets` directly into a running Isaac Sim `job_id`'s `control.json`.

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| robot | str | No | `'saschibot'`, `'nori_a3'`, or `'supervisor'` (default: `'saschibot'`) |
| task | str | No | Manipulation or navigation task name (default: `'bimanual_reach'`) |
| cycles | int | No | Number of 50 Hz control cycles (default: `50`) |
| job_id | str | No | Optional active Isaac Sim `job_id` to receive `joint_targets` |

---

### isaac_pipeline

**Description:** Orchestrates the 10-stage CAD -> OpenUSD -> Isaac Lab / Newton -> ROS 2 -> Active Inference pipeline and SOTA model families (`gr00t_n1_5`, `pi0_5_fast`, `smolvla`, `rsl_rl_ppo`, `newton_warp`).

**Inputs:**
| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| operation | str | No | `'status'`, `'list_models'`, or `'run_stage'` |
| stage | str | No | Pipeline stage ID (`01_cad_to_usd` .. `10_mujoco_closed_loop`) |
| robot | str | No | `'saschibot'` or `'nori_a3'` |
| model_family | str | No | `'gr00t_n1_5'`, `'pi0_5_fast'`, `'smolvla'`, `'rsl_rl_ppo'`, or `'newton_warp'` |
| num_envs | int | No | Parallel GPU environments (default: `4096`) |
| dry_run | bool | No | Preview execution command without launching (default: `True`) |

## Live session

One Isaac Sim process per machine, shared by the MCP server and the webapp. It boots in 20
to 40 seconds and ends itself after 30 unused minutes.

Typical use:

```python
session_start()
stage_open("saschibot_sim")
robot_move({"left_elbow": -0.6})
session_step(steps=120)
robot_state()
camera_image()
session_stop()
```

### Live session

#### `session_start`

Start the live Isaac Sim session. One per machine; it stays up between calls.

Booting takes 20 to 40 seconds, then every other tool answers at once. Refuses with
error_type gpu_busy when the card is too full (use gpu_status and free_gpu). The
session ends by itself after idle_minutes without use, so it never blocks the GPU.

min_free_mib: GPU memory that must be free. 0 skips the check.
wait_seconds: how long to wait for the boot, 0 to return at once.

**Return Format**

Dict with success, state (starting, stopped, playing, paused), message

**Examples**

session_start()
session_start(min_free_mib=12000, idle_minutes=120)

#### `session_status`

What the live session is doing: off, starting, stopped, playing, paused, busy or crashed.

**Return Format**

Dict with success, state, scene, sim_time, robots, recording, last_error

**Examples**

session_status()

#### `session_play`

Let the simulation run. realtime=false runs as fast as the machine can.

**Return Format**

Dict with success, state, sim_time

**Examples**

session_play()

#### `session_pause`

Freeze the simulation where it is. session_play continues it.

**Return Format**

Dict with success, state, sim_time

**Examples**

session_pause()

#### `session_step`

Advance exactly this many physics steps (60 are one second), then hold.

**Return Format**

Dict with success, steps, advanced_s, sim_time

**Examples**

session_step(steps=120)

#### `session_reset`

Put everything back where the stage had it at the start.

**Return Format**

Dict with success, state, sim_time

**Examples**

session_reset()

#### `session_log`

The last lines of Isaac's own log, for finding out why something failed.

**Return Format**

Dict with success, lines

**Examples**

session_log(lines=80)

#### `session_stop`

End the live session and free the GPU. Unsaved changes to the stage are lost.

**Return Format**

Dict with success, message, forced

**Examples**

session_stop()

### Stage

#### `stage_open`

Open a scene in the live session, replacing what is there.

scene: a depot name (see list_scenes) or the path of a USD file

**Return Format**

Dict with success, scene, robots, state

**Examples**

stage_open("saschibot_sim")

#### `stage_new`

Start an empty stage with a sun and an endless floor, replacing what is there.

**Return Format**

Dict with success, scene, state

**Examples**

stage_new()

#### `stage_save`

Save the stage into the scene depot. Stops the simulation and saves the resting state.

name: letters, digits, _ and -. An existing scene of that name is not overwritten.

**Return Format**

Dict with success, name, path, size_kb

**Examples**

stage_save("my_test_course")

#### `stage_tree`

What is on the stage, as a tree. Tags say what is a robot, a body or a collider.

**Return Format**

Dict with success, tree (path, name, type, tags, children), shown

**Examples**

stage_tree()
stage_tree(path="/World/Saschibot", depth=2)

#### `prim_info`

Everything about one thing on the stage: type, size, attributes, live pose, mass.

**Return Format**

Dict with success, type, schemas, attributes, size, pose, mass_kg

**Examples**

prim_info("/World/Ball")

#### `add_object`

Put a solid object on the stage; it falls, rolls and collides.

name: it becomes /World/<name>
position: centre in metres, default [0, 0, 1]
size: metres in x, y, z, default 0.2 each. Round shapes use x as diameter, z as height.
fixed: true for walls and tables that never move
rotation_deg: roll, pitch, yaw
color: red, green, blue from 0 to 1

**Return Format**

Dict with success, path

**Examples**

add_object("Ball", shape="sphere", position=[0.5, 0, 2])
add_object("Table", size=[1, 0.6, 0.7], position=[1, 0, 0.35], fixed=True)

#### `add_model`

Put a robot or other USD model on the stage, also while the simulation runs.

model: a depot name, the path of a USD file, or an address from asset_browse
    (nvidia:Isaac/Robots/...), which is downloaded on first use. From a whole scene
    with a robot in it, only the robot is taken.

**Return Format**

Dict with success, path, robots_added, size

**Examples**

add_model("nori_a3_sim", "Nori", position=[0, 1.5, 0])
add_model("nvidia:Isaac/Robots/FrankaRobotics/FrankaPanda/franka.usd", "Franka")

#### `asset_browse`

Look through NVIDIA's online library of robots, sensors, props and environments.

**Return Format**

Dict with success, folder, folders, models (addresses for add_model)

**Examples**

asset_browse()
asset_browse("Isaac/Robots/Unitree")

#### `prim_move`

Put an object or a whole robot somewhere else at once.

**Return Format**

Dict with success, path, position, rotation_deg

**Examples**

prim_move("/World/Ball", position=[0, 0, 3])

#### `prim_color`

Paint a shape. color is red, green, blue from 0 to 1.

**Return Format**

Dict with success, path, color

**Examples**

prim_color("/World/Ball", [1, 0.2, 0.1])

#### `prim_delete`

Remove something from the stage.

**Return Format**

Dict with success, deleted, robots_removed

**Examples**

prim_delete("/World/Ball")

#### `set_gravity`

Change gravity, in m/s2: -9.81 Earth, -3.72 Mars, -1.62 Moon, 0 none.

**Return Format**

Dict with success, gravity_z

**Examples**

set_gravity(-1.62)

#### `push`

Shove a body once, for example to test whether a robot keeps its balance.

path: a moving body (tag "body" in stage_tree), such as one link of a robot
impulse: newton seconds in x, y, z; 1 Ns gives 1 kg a speed of 1 m/s
point: where to push, default the body's origin

**Return Format**

Dict with success, path, impulse_ns, at

**Examples**

push("/World/Saschibot/head", [15, 0, 0])

#### `raycast`

Measure what lies in a direction: the first collider hit and how far away it is.

**Return Format**

Dict with success, hit, path, distance_m, point, normal

**Examples**

raycast([0, 0, 0.5], [1, 0, 0])

### Robots

#### `robot_state`

Joint positions, speeds, targets and limits, and where the robot stands.

robot: its name from session_status; not needed when there is only one
bodies: also the pose of every link

**Return Format**

Dict with success, robot, base, joints {name: position, velocity, target, mode,
lower, upper, unit}, bodies

**Examples**

robot_state()

#### `robot_move`

Move joints to positions (radians or metres) with the robot's own motors.

Targets outside a joint's limits are refused and nothing is sent. The answer says what
was sent; whether the robot got there is in robot_state.

**Return Format**

Dict with success, robot, sent

**Examples**

robot_move({"left_elbow": -0.6, "lift_stage3": 0.2})

#### `robot_drive`

Turn joints at a constant speed (rad/s), for wheels. They keep turning until told otherwise.

**Return Format**

Dict with success, robot, sent

**Examples**

robot_drive({"wheel_L_spin": 4, "wheel_R_spin": 4})

#### `robot_teleport`

Set joints to positions at once, without physically moving there.

**Return Format**

Dict with success, robot, set

**Examples**

robot_teleport({"left_elbow": 0})

#### `robot_stop`

The red button: every robot stops its wheels and holds the pose it has now.

**Return Format**

Dict with success, held

**Examples**

robot_stop()

#### `record_start`

Record a robot's joints and position to a CSV file, one row per physics step.

**Return Format**

Dict with success, path, robot

**Examples**

record_start("wave")

#### `record_stop`

Finish the recording.

**Return Format**

Dict with success, path, rows

**Examples**

record_stop()

### Camera

#### `camera_look`

Aim the camera at a point or at something on the stage. Without arguments it frames everything that moves.

target: a path such as /World/Franka, or [x, y, z]
eye: where the camera stands, default a good distance away

**Return Format**

Dict with success, eye, target

**Examples**

camera_look("/World/Saschibot")
camera_look([0, 0, 0.5], eye=[3, 0, 1])

#### `camera_image`

A rendered picture of the simulation, so you can see what is going on.

**Return Format**

The picture, with sim_time, width and height

**Examples**

camera_image()

#### `camera_depth`

A distance picture from the same camera: warm is near, dark blue is far.

**Return Format**

The picture, with near_m, far_m and centre_m in metres

**Examples**

camera_depth()
