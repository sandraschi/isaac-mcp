import {
  Hand,
  Layers,
  Pause,
  Play,
  Plus,
  Power,
  RotateCcw,
  Save,
  StepForward,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import LiveView from "../components/LiveView";
import RobotPanel from "../components/RobotPanel";
import { AddPanel, Selected, Tree } from "../components/StagePanels";
import { API_BASE } from "../lib/api";
import {
  openScene,
  run,
  type SessionStatus,
  saveScene,
  sessionStatus,
  startSession,
  stopSession,
  type TreeNode,
} from "../lib/session";

const GRAVITY = [
  { z: -9.81, label: "Earth" },
  { z: -3.72, label: "Mars" },
  { z: -1.62, label: "Moon" },
  { z: 0, label: "None" },
];
const TABS = ["Robot", "Add", "Stage"] as const;

export default function Viewport() {
  const [status, setStatus] = useState<SessionStatus | null>(null);
  const [note, setNote] = useState<{ text: string; gpu?: boolean } | null>(
    null,
  );
  const [scenes, setScenes] = useState<string[]>([]);
  const [tree, setTree] = useState<TreeNode[]>([]);
  const [picked, setPicked] = useState<TreeNode | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]>("Robot");
  const [mode, setMode] = useState<"rgb" | "depth">("rgb");
  const [opening, setOpening] = useState("");
  const [gravity, setGravity] = useState(-9.81);

  const say = useCallback((text?: string) => {
    setNote(text ? { text } : null);
  }, []);

  const refresh = useCallback(async () => setStatus(await sessionStatus()), []);

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 1000);
    return () => clearInterval(t);
  }, [refresh]);

  useEffect(() => {
    fetch(`${API_BASE}/api/scenes`)
      .then((r) => r.json())
      .then((d) =>
        setScenes(
          Object.entries(d.scenes ?? {})
            .filter(([, v]) =>
              /\.usd[acz]?$/.test((v as { format: string }).format),
            )
            .map(([k]) => k),
        ),
      )
      .catch(() => setScenes([]));
  }, []);

  const state = status?.state ?? "off";
  const up = ["playing", "paused", "stopped"].includes(state);
  const hasStage = up && !!status?.scene;
  const playing = state === "playing";

  const loadTree = useCallback(async () => {
    const r = await run<{ tree: TreeNode }>("stage_tree", {
      path: "/World",
      depth: 4,
    });
    setTree(r.success ? (r.tree.children ?? []) : []);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new scene or robot means a new tree
  useEffect(() => {
    if (hasStage) loadTree();
    else setTree([]);
    setPicked(null);
  }, [hasStage, status?.scene, status?.robots?.length, loadTree]);

  const act = useCallback(
    async (command: string, args: object = {}) => {
      const r = await run(command, args);
      setNote(r.success ? null : { text: r.error ?? "That did not work" });
      refresh();
      return r.success;
    },
    [refresh],
  );

  const open = async (scene: string) => {
    setOpening(scene);
    const r = scene
      ? await openScene(scene)
      : await run("stage_new", { ground: true });
    setOpening("");
    setGravity(-9.81);
    setNote(r.success ? null : { text: r.error ?? "It did not open" });
    if (r.success) setTab(scene ? "Robot" : "Add");
    refresh();
  };

  const start = async () => {
    setNote(null);
    const r = await startSession();
    if (!r.success)
      setNote({
        text: r.error ?? "Isaac did not start",
        gpu: r.error_type === "gpu_busy",
      });
    refresh();
  };

  useEffect(() => {
    if (!hasStage) return;
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (/INPUT|SELECT|TEXTAREA|BUTTON/.test(el.tagName) || e.ctrlKey) return;
      if (e.key === " ") {
        e.preventDefault();
        act(playing ? "pause" : "play");
      } else if (e.key === ".") act("step", { steps: 1 });
      else if (e.key === "Escape") act("robot_stop");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [hasStage, playing, act]);

  const tool =
    "flex items-center gap-1.5 rounded-lg bg-slate-700 hover:bg-slate-600 border border-slate-500 px-3 py-2 text-sm text-slate-100 disabled:opacity-40";
  const card = "bg-slate-800 border border-slate-700 rounded-2xl p-4";

  return (
    <div data-testid="viewport-page">
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <h1 className="text-2xl font-bold mr-3">Live simulation</h1>
        {hasStage && (
          <>
            <button
              type="button"
              className="flex items-center gap-1.5 rounded-lg bg-cyan-600 hover:bg-cyan-500 px-4 py-2 text-sm font-semibold text-white"
              onClick={() => act(playing ? "pause" : "play")}
              title="Space"
              data-testid="play"
            >
              {playing ? <Pause size={17} /> : <Play size={17} />}
              {playing ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              className={tool}
              onClick={() => act("step", { steps: 1 })}
              title="One physics step (.)"
            >
              <StepForward size={16} /> Step
            </button>
            <button
              type="button"
              className={tool}
              onClick={() => act("reset")}
              data-testid="reset"
            >
              <RotateCcw size={16} /> Reset
            </button>
            <button
              type="button"
              className="flex items-center gap-1.5 rounded-lg bg-red-600 hover:bg-red-500 px-4 py-2 text-sm font-semibold text-white"
              onClick={() => act("robot_stop")}
              title="Every robot stops and holds its pose (Esc)"
              data-testid="robot-stop"
            >
              <Hand size={17} /> Stop robots
            </button>
            <span
              className="text-sm text-slate-200 tabular-nums ml-1"
              data-testid="sim-time"
            >
              {(status?.sim_time ?? 0).toFixed(1)} s
            </span>
          </>
        )}
        {up && (
          <button
            type="button"
            className={`${tool} ml-auto`}
            onClick={async () => {
              setNote(null);
              const r = await stopSession();
              if (!r.success) say(r.error);
              refresh();
            }}
            title="Ends Isaac and frees the graphics card"
            data-testid="session-stop"
          >
            <Power size={16} /> Shut down
          </button>
        )}
      </div>

      {note && (
        <div
          className="mb-4 rounded-xl border border-amber-500 bg-amber-950 text-amber-50 text-sm px-4 py-3 flex items-center gap-3"
          data-testid="viewport-note"
        >
          <span className="flex-1">{note.text}</span>
          {note.gpu && (
            <Link to="/gpu" className="underline font-semibold">
              Make room on the GPU
            </Link>
          )}
          <button
            type="button"
            onClick={() => setNote(null)}
            className="underline"
          >
            Close
          </button>
        </div>
      )}

      {!up && (
        <div className={`${card} max-w-2xl`} data-testid="session-off">
          {state === "starting" || state === "busy" ? (
            <>
              <h2 className="text-lg font-semibold mb-2">
                {state === "busy" ? "Isaac is busy" : "Isaac is starting"}
              </h2>
              <p className="text-sm text-slate-200 mb-4">
                {state === "busy"
                  ? "It is working on something big, usually loading a model."
                  : "This takes 20 to 40 seconds. After that everything answers at once."}
              </p>
              <div className="h-2 rounded-full bg-slate-700 overflow-hidden">
                <div
                  className="h-full bg-cyan-500 transition-all duration-1000"
                  style={{
                    width: `${Math.min(95, (status?.for_s ?? 0) * 3.2)}%`,
                  }}
                />
              </div>
            </>
          ) : (
            <>
              <h2 className="text-lg font-semibold mb-2">
                {status === null
                  ? "Looking for the backend..."
                  : state === "crashed"
                    ? "Isaac crashed"
                    : "Isaac is off"}
              </h2>
              <p className="text-sm text-slate-200 mb-4">
                {state === "crashed"
                  ? status?.error
                  : "Start it to open a robot, move its joints, drop things on it and watch it live. It needs about 8 GB of free graphics memory and shuts itself down after 30 unused minutes."}
              </p>
              <button
                type="button"
                className="flex items-center gap-2 rounded-xl bg-cyan-600 hover:bg-cyan-500 px-5 py-2.5 font-semibold text-white disabled:opacity-40"
                onClick={start}
                disabled={status === null}
                data-testid="session-start"
              >
                <Power size={18} /> Start Isaac
              </button>
            </>
          )}
        </div>
      )}

      {up && (
        <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_22rem] gap-4 items-start">
          <div>
            {hasStage ? (
              <LiveView
                scene={`${status?.scene}`}
                camera={status?.camera}
                mode={mode}
              />
            ) : (
              <div className="aspect-video w-full rounded-2xl border border-dashed border-slate-500 flex items-center justify-center text-slate-200">
                Choose a scene below to begin
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2 mt-3">
              <span className="text-sm text-slate-200">Open</span>
              {scenes.map((s) => (
                <button
                  key={s}
                  type="button"
                  className={tool}
                  disabled={opening !== ""}
                  onClick={() => open(s)}
                  data-testid={`open-${s}`}
                >
                  <Layers size={15} /> {opening === s ? "Opening..." : s}
                </button>
              ))}
              <button
                type="button"
                className={tool}
                disabled={opening !== ""}
                onClick={() => open("")}
                data-testid="open-empty"
              >
                <Plus size={15} /> Empty stage
              </button>
              {hasStage && (
                <>
                  <button
                    type="button"
                    className={`${tool} ml-auto`}
                    onClick={() => setMode(mode === "rgb" ? "depth" : "rgb")}
                    data-testid="view-mode"
                  >
                    {mode === "rgb" ? "Show distance" : "Show colour"}
                  </button>
                  <select
                    className="bg-slate-700 border border-slate-500 rounded-lg px-2 py-2 text-sm text-slate-100"
                    value={gravity}
                    onChange={(e) => {
                      const z = Number(e.target.value);
                      setGravity(z);
                      act("gravity", { z });
                    }}
                    aria-label="Gravity"
                  >
                    {GRAVITY.map((g) => (
                      <option key={g.label} value={g.z}>
                        Gravity: {g.label}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className={tool}
                    onClick={async () => {
                      const name = window.prompt(
                        "Save this stage as (letters, digits, _ and -)",
                      );
                      if (!name) return;
                      const r = await saveScene(name);
                      say(r.success ? `Saved as ${r.name}` : r.error);
                      if (r.success) setScenes([...scenes, name]);
                      refresh();
                    }}
                  >
                    <Save size={15} /> Save
                  </button>
                </>
              )}
            </div>
          </div>

          {hasStage && (
            <div className={card}>
              <div className="flex gap-1 mb-4 bg-slate-900 rounded-xl p-1">
                {TABS.map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => setTab(t)}
                    className={`flex-1 rounded-lg py-1.5 text-sm font-medium ${tab === t ? "bg-cyan-700 text-white" : "text-slate-200 hover:bg-slate-700"}`}
                    data-testid={`tab-${t}`}
                  >
                    {t}
                  </button>
                ))}
              </div>
              {tab === "Robot" && (
                <RobotPanel
                  robots={status?.robots ?? []}
                  playing={playing}
                  recording={!!status?.recording}
                  say={say}
                />
              )}
              {tab === "Add" && (
                <AddPanel
                  taken={tree.map((n) => n.name)}
                  scenes={scenes}
                  target={status?.camera?.target ?? [0, 0, 0]}
                  eye={status?.camera?.eye ?? [2, -2, 1]}
                  onChanged={loadTree}
                  say={say}
                />
              )}
              {tab === "Stage" && (
                <>
                  <Tree
                    nodes={tree}
                    picked={picked?.path ?? ""}
                    onPick={setPicked}
                  />
                  {picked && (
                    <Selected
                      node={picked}
                      playing={playing}
                      onChanged={() => {
                        setPicked(null);
                        loadTree();
                      }}
                      say={say}
                    />
                  )}
                </>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
