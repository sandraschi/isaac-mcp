import { useEffect, useMemo, useRef, useState } from "react";
import { API_BASE } from "../lib/api";
import { latest, run, type Vec3 } from "../lib/session";

interface Props {
  scene: string;
  camera?: { eye: Vec3; target: Vec3 };
  mode: "rgb" | "depth";
}

/** The rendered picture from Isaac. Drag turns, wheel zooms, shift-drag slides. */
export default function LiveView({ scene, camera, mode }: Props) {
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const [seen, setSeen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const cam = useRef(camera);
  const drag = useRef<{ x: number; y: number; slide: boolean } | null>(null);
  const touched = useRef(0);
  const aim = useMemo(
    () => latest((c: { eye: Vec3; target: Vec3 }) => run("camera_look", c)),
    [],
  );

  // Follow the server's camera, except just after the user moved it here.
  if (camera && Date.now() - touched.current > 1500) cam.current = camera;

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new scene or mode is a new stream
  useEffect(() => {
    setSeen(false);
    setFailed(false);
  }, [scene, mode, attempt]);

  useEffect(() => {
    if (!failed) return;
    const t = setTimeout(() => setAttempt((n) => n + 1), 2000);
    return () => clearTimeout(t);
  }, [failed]);

  const move = (change: (eye: Vec3, target: Vec3) => [Vec3, Vec3]) => {
    if (!cam.current) return;
    const [eye, target] = change(cam.current.eye, cam.current.target);
    cam.current = { eye, target };
    touched.current = Date.now();
    aim(cam.current);
  };

  const orbit = (dx: number, dy: number) =>
    move((eye, t) => {
      const [x, y, z] = [eye[0] - t[0], eye[1] - t[1], eye[2] - t[2]];
      const r = Math.hypot(x, y, z);
      const yaw = Math.atan2(y, x) - dx * 0.008;
      const pitch = Math.min(
        1.5,
        Math.max(-0.2, Math.asin(z / r) + dy * 0.008),
      );
      return [
        [
          t[0] + r * Math.cos(pitch) * Math.cos(yaw),
          t[1] + r * Math.cos(pitch) * Math.sin(yaw),
          t[2] + r * Math.sin(pitch),
        ],
        t,
      ];
    });

  const slide = (dx: number, dy: number) =>
    move((eye, t) => {
      const [x, y, z] = [eye[0] - t[0], eye[1] - t[1], eye[2] - t[2]];
      const k = Math.hypot(x, y, z) * 0.0012;
      const flat = Math.hypot(x, y) || 1;
      const by: Vec3 = [(y / flat) * dx * k, (-x / flat) * dx * k, dy * k];
      return [
        [eye[0] + by[0], eye[1] + by[1], eye[2] + by[2]],
        [t[0] + by[0], t[1] + by[1], t[2] + by[2]],
      ];
    });

  // React attaches wheel handlers as passive, which cannot stop the page from scrolling.
  // biome-ignore lint/correctness/useExhaustiveDependencies: move only uses refs
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey) return; // that is the page zoom
      e.preventDefault();
      const f = e.deltaY > 0 ? 1.12 : 0.89;
      move((eye, t) => {
        const r = Math.hypot(eye[0] - t[0], eye[1] - t[1], eye[2] - t[2]) * f;
        if (r < 0.1 || r > 200) return [eye, t];
        return [
          [
            t[0] + (eye[0] - t[0]) * f,
            t[1] + (eye[1] - t[1]) * f,
            t[2] + (eye[2] - t[2]) * f,
          ],
          t,
        ];
      });
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  return (
    <div
      ref={box}
      className="relative aspect-video w-full overflow-hidden rounded-2xl bg-black border border-slate-700 cursor-grab active:cursor-grabbing select-none touch-none"
      onPointerDown={(e) => {
        drag.current = { x: e.clientX, y: e.clientY, slide: e.shiftKey };
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={(e) => {
        const d = drag.current;
        if (!d) return;
        const [dx, dy] = [e.clientX - d.x, e.clientY - d.y];
        if (Math.abs(dx) + Math.abs(dy) < 2) return;
        d.x = e.clientX;
        d.y = e.clientY;
        (d.slide ? slide : orbit)(dx, dy);
      }}
      onPointerUp={() => {
        drag.current = null;
      }}
      onDoubleClick={() => {
        touched.current = 0;
        run("camera_look");
      }}
      role="application"
      aria-label="Live view: drag to turn, wheel to zoom"
      data-testid="live-view"
    >
      <img
        key={`${scene}|${mode}|${attempt}`}
        src={`${API_BASE}/api/session/stream?mode=${mode}&n=${attempt}`}
        alt="The simulation as Isaac renders it"
        draggable={false}
        className="w-full h-full object-contain"
        onLoad={() => setSeen(true)}
        onError={() => setFailed(true)}
        data-testid="live-picture"
      />
      {!seen && (
        <div className="absolute inset-0 flex items-center justify-center text-slate-200 text-sm bg-slate-950/70">
          {failed ? "No picture yet, trying again..." : "Waiting for Isaac..."}
        </div>
      )}
      <div className="absolute left-3 bottom-3 text-xs text-slate-100 bg-slate-950/75 rounded-lg px-2.5 py-1 pointer-events-none">
        Drag to turn, wheel to zoom, shift-drag to slide, double-click to see
        everything
      </div>
    </div>
  );
}
