import {
  Bot,
  Box,
  ChevronRight,
  Crosshair,
  Cylinder,
  Folder,
  RectangleVertical,
  Sun,
  Trash2,
  Volleyball,
  Zap,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { addModel, run, type TreeNode, type Vec3 } from "../lib/session";

const COLORS: Vec3[] = [
  [0.95, 0.45, 0.1],
  [0.1, 0.65, 0.85],
  [0.9, 0.2, 0.35],
  [0.35, 0.75, 0.3],
  [0.95, 0.8, 0.15],
];

export function freeName(base: string, taken: string[]): string {
  const clean = base.replace(/[^A-Za-z0-9_]/g, "_").replace(/^(\d)/, "_$1");
  if (!taken.includes(clean)) return clean;
  let n = 2;
  while (taken.includes(`${clean}_${n}`)) n++;
  return `${clean}_${n}`;
}

function IconFor({ node }: { node: TreeNode }) {
  const size = 15;
  if (node.tags.includes("robot"))
    return <Bot size={size} className="text-cyan-300" />;
  if (/Light/.test(node.type))
    return <Sun size={size} className="text-amber-300" />;
  if (node.type === "Sphere") return <Volleyball size={size} />;
  if (/Cylinder|Capsule|Cone/.test(node.type)) return <Cylinder size={size} />;
  if (node.type === "Xform" || node.type === "Scope")
    return <Folder size={size} className="text-slate-300" />;
  return <Box size={size} />;
}

function Row({
  node,
  depth,
  picked,
  onPick,
}: {
  node: TreeNode;
  depth: number;
  picked: string;
  onPick: (n: TreeNode) => void;
}) {
  const [open, setOpen] = useState(depth < 1);
  const kids = node.children ?? [];
  return (
    <>
      <div
        className={`flex items-center rounded-md ${picked === node.path ? "bg-cyan-800" : "hover:bg-slate-700"}`}
        style={{ paddingLeft: depth * 14 }}
      >
        <button
          type="button"
          className={`p-1 ${kids.length ? "" : "invisible"}`}
          onClick={() => setOpen(!open)}
          aria-label={open ? "Close" : "Open"}
        >
          <ChevronRight
            size={14}
            className={open ? "rotate-90 transition" : "transition"}
          />
        </button>
        <button
          type="button"
          className="flex-1 flex items-center gap-2 py-1 pr-2 text-left text-sm text-slate-100 truncate"
          onClick={() => onPick(node)}
          title={node.path}
        >
          <IconFor node={node} />
          <span className="truncate">{node.name}</span>
        </button>
      </div>
      {open &&
        kids.map((k) => (
          <Row
            key={k.path}
            node={k}
            depth={depth + 1}
            picked={picked}
            onPick={onPick}
          />
        ))}
    </>
  );
}

export function Tree({
  nodes,
  picked,
  onPick,
}: {
  nodes: TreeNode[];
  picked: string;
  onPick: (n: TreeNode) => void;
}) {
  if (nodes.length === 0) {
    return <p className="text-sm text-slate-200">Nothing on the stage.</p>;
  }
  return (
    <div className="max-h-[30rem] overflow-auto" data-testid="stage-tree">
      {nodes.map((n) => (
        <Row key={n.path} node={n} depth={0} picked={picked} onPick={onPick} />
      ))}
    </div>
  );
}

export function Selected({
  node,
  playing,
  onChanged,
  say,
}: {
  node: TreeNode;
  playing: boolean;
  onChanged: () => void;
  say: (error?: string) => void;
}) {
  const act = async (command: string, args: object, changed = false) => {
    const r = await run(command, { path: node.path, ...args });
    say(r.success ? undefined : r.error);
    if (changed) onChanged();
  };
  const btn =
    "flex items-center gap-1.5 rounded-lg bg-slate-700 hover:bg-slate-600 border border-slate-500 px-2.5 py-1.5 text-sm text-slate-100 disabled:opacity-40";
  return (
    <div
      className="mt-3 pt-3 border-t border-slate-600"
      data-testid="stage-selected"
    >
      <p className="text-sm text-slate-100 break-all mb-2">{node.path}</p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={btn}
          onClick={async () => {
            const r = await run("camera_look", { target: node.path });
            say(r.success ? undefined : r.error);
          }}
        >
          <Crosshair size={15} /> Look at
        </button>
        {node.tags.includes("body") && (
          <button
            type="button"
            className={btn}
            disabled={!playing}
            title={playing ? "A sideways shove" : "Only while playing"}
            onClick={() => act("push", { impulse: [6, 0, 2] })}
          >
            <Zap size={15} /> Push
          </button>
        )}
        <button
          type="button"
          className={`${btn} hover:!bg-red-800`}
          onClick={() => act("prim_delete", {}, true)}
          data-testid="stage-delete"
        >
          <Trash2 size={15} /> Delete
        </button>
      </div>
    </div>
  );
}

export function AddPanel({
  taken,
  scenes,
  target,
  eye,
  onChanged,
  say,
}: {
  taken: string[];
  scenes: string[];
  target: Vec3;
  eye: Vec3;
  onChanged: () => void;
  say: (error?: string) => void;
}) {
  const [folder, setFolder] = useState("Isaac/Robots");
  const [list, setList] = useState<{
    folders: string[];
    models: string[];
  } | null>(null);
  const [busy, setBusy] = useState("");

  // On the camera's side of what you look at, so it lands in view and not inside the robot.
  const spot = (z: number): Vec3 => {
    const facing = Math.atan2(eye[1] - target[1], eye[0] - target[0]);
    const angle = facing + (Math.random() - 0.5) * 1.6;
    const away = 0.6 + Math.random() * 0.3;
    return [
      target[0] + Math.cos(angle) * away,
      target[1] + Math.sin(angle) * away,
      z,
    ];
  };

  const shape = async (base: string, args: object) => {
    const color = COLORS[Math.floor(Math.random() * COLORS.length)];
    const r = await run("add_object", {
      name: freeName(base, taken),
      color,
      ...args,
    });
    say(r.success ? undefined : r.error);
    onChanged();
  };

  const model = async (address: string) => {
    setBusy(address);
    const base =
      address
        .split("/")
        .pop()
        ?.replace(/\.\w+$/, "") ?? "Model";
    const r = await addModel(address, freeName(base, taken), [
      target[0],
      target[1] + 1.2,
      0,
    ]);
    setBusy("");
    say(r.success ? undefined : r.error);
    onChanged();
  };

  const browse = useCallback(
    async (where: string) => {
      setBusy(where);
      const r = await run<{ folders: string[]; models: string[] }>(
        "asset_browse",
        { folder: where },
      );
      setBusy("");
      if (r.success) {
        setFolder(where);
        setList(r);
      } else say(r.error);
    },
    [say],
  );

  useEffect(() => {
    browse("Isaac/Robots");
  }, [browse]);

  const tile =
    "flex flex-col items-center gap-1 rounded-xl bg-slate-700 hover:bg-slate-600 border border-slate-500 py-3 text-sm text-slate-100";
  const crumbs = folder.split("/");
  return (
    <div data-testid="add-panel">
      <h3 className="text-sm font-semibold mb-2">Drop something</h3>
      <div className="grid grid-cols-4 gap-2 mb-5">
        <button
          type="button"
          className={tile}
          onClick={() =>
            shape("Box", { position: spot(1.8), size: [0.2, 0.2, 0.2] })
          }
          data-testid="add-box"
        >
          <Box size={22} /> Box
        </button>
        <button
          type="button"
          className={tile}
          onClick={() =>
            shape("Ball", {
              shape: "sphere",
              position: spot(1.8),
              size: [0.22, 0.22, 0.22],
            })
          }
          data-testid="add-ball"
        >
          <Volleyball size={22} /> Ball
        </button>
        <button
          type="button"
          className={tile}
          onClick={() =>
            shape("Can", {
              shape: "cylinder",
              position: spot(1.8),
              size: [0.14, 0.14, 0.3],
            })
          }
        >
          <Cylinder size={22} /> Can
        </button>
        <button
          type="button"
          className={tile}
          onClick={() =>
            shape("Wall", {
              position: [target[0] + 1.5, target[1], 0.4],
              size: [0.1, 2, 0.8],
              fixed: true,
            })
          }
        >
          <RectangleVertical size={22} /> Wall
        </button>
      </div>

      {scenes.length > 0 && (
        <>
          <h3 className="text-sm font-semibold mb-2">Your robots</h3>
          <div className="flex flex-wrap gap-2 mb-5">
            {scenes.map((s) => (
              <button
                key={s}
                type="button"
                disabled={busy !== ""}
                onClick={() => model(s)}
                className="flex items-center gap-1.5 rounded-lg bg-slate-700 hover:bg-slate-600 border border-slate-500 px-2.5 py-1.5 text-sm text-slate-100 disabled:opacity-50"
              >
                <Bot size={15} className="text-cyan-300" />
                {busy === s ? "Adding..." : s}
              </button>
            ))}
          </div>
        </>
      )}

      <h3 className="text-sm font-semibold mb-1">NVIDIA's library</h3>
      <div className="flex flex-wrap items-center text-sm mb-2">
        {crumbs.slice(1).map((c, i) => (
          <button
            key={crumbs.slice(0, i + 2).join("/")}
            type="button"
            className="text-cyan-300 hover:underline mr-1.5"
            onClick={() => browse(crumbs.slice(0, i + 2).join("/"))}
          >
            {c} /
          </button>
        ))}
      </div>
      <div
        className="max-h-64 overflow-y-auto rounded-lg border border-slate-600"
        data-testid="library"
      >
        {!list && (
          <p className="p-3 text-sm text-slate-200">Asking NVIDIA...</p>
        )}
        {list?.folders.map((f) => (
          <button
            key={f}
            type="button"
            disabled={busy !== ""}
            className="w-full flex items-center gap-2 px-3 py-1.5 text-sm text-left text-slate-100 hover:bg-slate-700"
            onClick={() => browse(`${folder}/${f}`)}
          >
            <Folder size={15} className="text-slate-300" /> {f}
          </button>
        ))}
        {list?.models.map((m) => (
          <button
            key={m}
            type="button"
            disabled={busy !== ""}
            className="w-full flex items-center gap-2 px-3 py-1.5 text-sm text-left text-slate-100 hover:bg-slate-700"
            onClick={() => model(m)}
          >
            <Bot size={15} className="text-cyan-300" />
            {m.split("/").pop()}
            <span className="ml-auto text-slate-300">
              {busy === m ? "Downloading..." : "Add"}
            </span>
          </button>
        ))}
        {list && list.folders.length + list.models.length === 0 && (
          <p className="p-3 text-sm text-slate-200">Nothing in here.</p>
        )}
      </div>
    </div>
  );
}
