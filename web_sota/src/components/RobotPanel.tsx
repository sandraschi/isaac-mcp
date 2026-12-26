import {
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  Circle,
  Square,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { type Joint, latest, type RobotState, run } from "../lib/session";

const DEG = 180 / Math.PI;
const WHEEL_SPEED = 5;

function show(value: number, unit: Joint["unit"]): string {
  return unit === "rad"
    ? `${(value * DEG).toFixed(0)}°`
    : `${(value * 100).toFixed(1)} cm`;
}

function nice(name: string): string {
  return name.replace(/_joint$/, "").replace(/_/g, " ");
}

/** The two wheels, when the robot has an obvious left and right one. */
function wheels(joints: Record<string, Joint>) {
  const free = Object.keys(joints).filter(
    (n) => joints[n].lower === null && joints[n].unit === "rad",
  );
  const left = free.filter((n) => /left|_l(_|$)/i.test(n));
  const right = free.filter((n) => /right|_r(_|$)/i.test(n));
  return left.length === 1 && right.length === 1
    ? { left: left[0], right: right[0] }
    : null;
}

function JointRow({
  name,
  joint,
  onMove,
}: {
  name: string;
  joint: Joint;
  onMove: (value: number) => void;
}) {
  const [held, setHeld] = useState<number | null>(null);
  const low = joint.lower ?? 0;
  const high = joint.upper ?? 0;
  const value = held ?? joint.target;
  const at = ((joint.position - low) / (high - low || 1)) * 100;
  const off = Math.abs(joint.position - joint.target);
  const late = off > (joint.unit === "rad" ? 0.05 : 0.01);
  return (
    <div className="py-1.5">
      <div className="flex justify-between text-sm">
        <span className="text-slate-100">{nice(name)}</span>
        <span
          className={late ? "text-amber-300" : "text-slate-200"}
          title={late ? "Not at its target" : "At its target"}
        >
          {show(joint.position, joint.unit)}
        </span>
      </div>
      <div className="relative">
        <input
          type="range"
          className="w-full accent-cyan-400"
          min={low}
          max={high}
          step={(high - low) / 400}
          value={value}
          onChange={(e) => {
            const v = Number(e.target.value);
            setHeld(v);
            onMove(v);
          }}
          onPointerUp={() => setTimeout(() => setHeld(null), 400)}
          onBlur={() => setHeld(null)}
          aria-label={nice(name)}
          data-testid={`joint-${name}`}
        />
        <div
          className="absolute -bottom-0.5 h-1 w-1.5 rounded bg-slate-100 pointer-events-none"
          style={{ left: `calc(${Math.min(100, Math.max(0, at))}% - 3px)` }}
        />
      </div>
    </div>
  );
}

export default function RobotPanel({
  robots,
  playing,
  recording,
  say,
}: {
  robots: string[];
  playing: boolean;
  recording: boolean;
  say: (error?: string) => void;
}) {
  const [picked, setPicked] = useState("");
  const [state, setState] = useState<RobotState | null>(null);
  const [filter, setFilter] = useState("");
  const robot = robots.includes(picked) ? picked : (robots[0] ?? "");

  useEffect(() => {
    if (!robot) {
      setState(null);
      return;
    }
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      const r = await run<RobotState>("robot_state", { robot });
      if (!live) return;
      setState(r.success ? r : null);
      timer = setTimeout(poll, playing ? 200 : 1000);
    };
    poll();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [robot, playing]);

  const move = useMemo(
    () =>
      latest(async (joints: Record<string, number>) => {
        const r = await run("robot_move", { robot, joints });
        if (!r.success) say(r.error);
      }),
    [robot, say],
  );
  const pair = state ? wheels(state.joints) : null;
  const [left, right] = [pair?.left, pair?.right];
  const drive = useMemo(
    () =>
      latest(async ([l, r]: [number, number]) => {
        if (!left || !right) return;
        const res = await run("robot_drive", {
          robot,
          joints: { [left]: l, [right]: r },
        });
        if (!res.success) say(res.error);
      }),
    [robot, left, right, say],
  );

  if (!robot) {
    return (
      <p className="text-sm text-slate-200">
        No robot here yet. Open a robot scene, or add one under Add.
      </p>
    );
  }
  if (!state) {
    return (
      <p className="text-sm text-slate-200" data-testid="robot-waiting">
        Press play to wake {robot} up.
      </p>
    );
  }

  const hold = (l: number, r: number) => ({
    onPointerDown: () => drive([l * WHEEL_SPEED, r * WHEEL_SPEED]),
    onPointerUp: () => drive([0, 0]),
    onPointerLeave: (e: React.PointerEvent) => {
      if (e.buttons) drive([0, 0]);
    },
  });
  const pad =
    "h-11 flex items-center justify-center rounded-lg bg-slate-700 hover:bg-slate-600 active:bg-cyan-600 text-slate-100 touch-none";
  const names = Object.keys(state.joints).filter(
    (n) =>
      state.joints[n].lower !== null &&
      !state.joints[n].follows &&
      nice(n).toLowerCase().includes(filter.toLowerCase()),
  );

  return (
    <div data-testid="robot-panel">
      <div className="flex items-center gap-2 mb-3">
        {robots.length > 1 ? (
          <select
            className="flex-1 bg-slate-700 border border-slate-500 rounded-lg px-2 py-1.5 text-sm text-slate-100"
            value={robot}
            onChange={(e) => setPicked(e.target.value)}
            aria-label="Robot"
          >
            {robots.map((r) => (
              <option key={r}>{r}</option>
            ))}
          </select>
        ) : (
          <h3 className="flex-1 text-base font-semibold">{robot}</h3>
        )}
        <button
          type="button"
          className={`flex items-center gap-1.5 text-sm rounded-lg px-3 py-1.5 border ${recording ? "bg-red-900 border-red-400 text-red-50" : "bg-slate-700 border-slate-500 text-slate-100 hover:bg-slate-600"}`}
          onClick={async () => {
            const r = await run<{ path: string; rows?: number }>(
              recording ? "record_stop" : "record_start",
              recording ? {} : { robot },
            );
            say(
              r.success
                ? recording
                  ? `Saved ${r.rows} rows to ${r.path}`
                  : undefined
                : r.error,
            );
          }}
          data-testid="record"
        >
          {recording ? (
            <Square size={14} />
          ) : (
            <Circle size={14} className="fill-red-500 text-red-500" />
          )}
          {recording ? "Stop recording" : "Record"}
        </button>
      </div>

      {pair && (
        <div className="mb-4">
          <p className="text-sm text-slate-200 mb-1.5">Drive (hold)</p>
          <div className="grid grid-cols-3 gap-1.5" data-testid="drive-pad">
            <span />
            <button
              type="button"
              className={pad}
              {...hold(1, 1)}
              aria-label="Forward"
            >
              <ArrowUp size={20} />
            </button>
            <span />
            <button
              type="button"
              className={pad}
              {...hold(-0.5, 0.5)}
              aria-label="Turn left"
            >
              <ArrowLeft size={20} />
            </button>
            <button
              type="button"
              className={pad}
              {...hold(-1, -1)}
              aria-label="Back"
            >
              <ArrowDown size={20} />
            </button>
            <button
              type="button"
              className={pad}
              {...hold(0.5, -0.5)}
              aria-label="Turn right"
            >
              <ArrowRight size={20} />
            </button>
          </div>
        </div>
      )}

      {Object.keys(state.joints).length > 8 && (
        <input
          className="w-full bg-slate-700 border border-slate-500 rounded-lg px-3 py-1.5 text-sm text-slate-100 placeholder:text-slate-300 mb-2"
          placeholder="Find a joint, for example elbow"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      )}
      <div className="max-h-[26rem] overflow-y-auto pr-2">
        {names.map((n) => (
          <JointRow
            key={`${robot}/${n}`}
            name={n}
            joint={state.joints[n]}
            onMove={(v) => move({ [n]: v })}
          />
        ))}
        {names.length === 0 && (
          <p className="text-sm text-slate-200">No joint by that name.</p>
        )}
      </div>
    </div>
  );
}
