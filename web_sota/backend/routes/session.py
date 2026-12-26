"""REST and video for the live Isaac session, used by the Viewport page."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from isaac_mcp import session

router = APIRouter(prefix="/api/session")

# What the page may ask for. The worker has its own fixed list; this one keeps the
# browser away from file paths: scenes are opened and saved by depot name only.
COMMANDS = {
    "play",
    "pause",
    "step",
    "reset",
    "stage_new",
    "stage_tree",
    "prim_info",
    "prim_delete",
    "prim_move",
    "prim_color",
    "add_object",
    "gravity",
    "push",
    "robot_state",
    "robot_move",
    "robot_drive",
    "robot_teleport",
    "robot_stop",
    "camera_look",
    "asset_browse",
    "record_start",
    "record_stop",
}


@router.get("")
async def status():
    return await asyncio.to_thread(session.status)


@router.post("/start")
async def start(body: dict):
    return await asyncio.to_thread(session.start, int(body.get("min_free_mib", 8000)))


@router.post("/stop")
async def stop():
    return await asyncio.to_thread(session.stop)


@router.get("/log")
async def log(lines: int = 60):
    return {"lines": await asyncio.to_thread(session.log_lines, max(1, min(lines, 400)))}


def _depot_model(name: str) -> str:
    from isaac_mcp import server

    if name.startswith("nvidia:"):
        return name
    entry = server._load_depot().get(name)
    if not entry:
        raise HTTPException(404, f"No scene '{name}' in the depot")
    return entry["path"]


@router.post("/open")
async def open_scene(body: dict):
    path = _depot_model(str(body.get("scene", "")))
    return (await asyncio.to_thread(session.call, "stage_open", path=path))[0]


@router.post("/add_model")
async def add_model(body: dict):
    uri = _depot_model(str(body.get("model", "")))
    args = {k: body[k] for k in ("name", "position", "rotation_deg", "scale") if k in body}
    return (await asyncio.to_thread(session.call, "add_model", uri=uri, **args))[0]


@router.post("/save")
async def save(body: dict):
    from isaac_mcp.server import mcp

    tool = await mcp.get_tool("stage_save")
    return await asyncio.to_thread(tool.fn, str(body.get("name", "")))


@router.post("/do/{command}")
async def do(command: str, body: dict):
    if command not in COMMANDS:
        raise HTTPException(404, f"Unknown command '{command}'")
    if "timeout" in body or "command" in body:
        raise HTTPException(422, "Bad argument")
    return (await asyncio.to_thread(session.call, command, **body))[0]


@router.get("/frame.jpg")
async def frame(mode: str = "rgb"):
    answer, blob = await asyncio.to_thread(session.call, "frame", mode=mode)
    if not answer["success"]:
        raise HTTPException(503, answer["error"])
    return Response(blob, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/stream")
async def stream(request: Request, mode: str = "rgb", fps: int = 15):
    """Motion JPEG: an <img> can show it directly. Ends when the page or Isaac goes away."""
    if mode not in ("rgb", "depth"):
        raise HTTPException(422, "mode must be rgb or depth")
    first, blob = await asyncio.to_thread(session.call, "frame", mode=mode)
    if not first["success"]:
        raise HTTPException(503, first["error"])
    pause = 1 / max(1, min(fps, 30))

    async def frames():
        picture, last, misses = blob, (first["sim_time"], first["eye"]), 0
        while not await request.is_disconnected():
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(picture)).encode()
                + b"\r\n\r\n"
                + picture
                + b"\r\n"
            )
            await asyncio.sleep(pause)
            answer, new = await asyncio.to_thread(session.call, "frame", mode=mode)
            if not answer["success"]:
                misses += 1
                if misses > 5 or answer["error_type"] == "no_session":
                    return
                await asyncio.sleep(1)
                continue
            misses, picture = 0, new
            now = (answer["sim_time"], answer["eye"])
            if now == last:
                # Standing still: a picture costs a full render, so take fewer.
                await asyncio.sleep(0.35)
            last = now

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")
