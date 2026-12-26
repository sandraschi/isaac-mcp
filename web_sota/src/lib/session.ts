import { API_BASE } from "./api";

export type Vec3 = [number, number, number];

export interface SessionStatus {
  state:
    | "off"
    | "starting"
    | "stopped"
    | "playing"
    | "paused"
    | "busy"
    | "crashed";
  scene?: string | null;
  sim_time?: number;
  robots?: string[];
  recording?: string | null;
  error?: string;
  last_end?: string;
  for_s?: number;
  camera?: { eye: Vec3; target: Vec3 };
}

export interface Joint {
  position: number;
  velocity: number;
  target: number;
  mode: "position" | "velocity";
  lower: number | null;
  upper: number | null;
  unit: "rad" | "m";
  /** The joint this one is geared to; it takes no commands of its own. */
  follows: string | null;
}

export interface RobotState {
  robot: string;
  path: string;
  base: { position: Vec3; orientation_wxyz: number[] };
  joints: Record<string, Joint>;
}

export interface TreeNode {
  path: string;
  name: string;
  type: string;
  tags: string[];
  children?: TreeNode[];
  more?: number;
}

export type Answer<T = object> = {
  success: boolean;
  error?: string;
  error_type?: string;
  message?: string;
} & T;

async function send<T>(path: string, body: object): Promise<Answer<T>> {
  try {
    const r = await fetch(`${API_BASE}/api/session/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json();
    if (!r.ok) {
      return {
        success: false,
        error: String(data.detail ?? "The backend refused"),
      } as Answer<T>;
    }
    return data;
  } catch {
    return {
      success: false,
      error: "The backend does not answer",
    } as Answer<T>;
  }
}

/** One command for the live session. The answer says success or why not. */
export function run<T = object>(command: string, args: object = {}) {
  return send<T>(`do/${command}`, args);
}

export const startSession = () => send<SessionStatus>("start", {});
export const stopSession = () => send("stop", {});
export const openScene = (scene: string) =>
  send<SessionStatus>("open", { scene });
export const saveScene = (name: string) =>
  send<{ name: string }>("save", { name });
export const addModel = (model: string, name: string, position: Vec3) =>
  send<{ path: string; robots_added: string[] }>("add_model", {
    model,
    name,
    position,
  });

export async function sessionStatus(): Promise<SessionStatus | null> {
  try {
    const r = await fetch(`${API_BASE}/api/session`);
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

/** Runs the newest call only: a dragged slider must not queue up old positions. */
export function latest<A>(fn: (arg: A) => Promise<unknown>) {
  let busy = false;
  let waiting: { arg: A } | null = null;
  const go = async (arg: A) => {
    if (busy) {
      waiting = { arg };
      return;
    }
    busy = true;
    try {
      await fn(arg);
    } finally {
      busy = false;
      if (waiting) {
        const next = waiting.arg;
        waiting = null;
        go(next);
      }
    }
  };
  return go;
}
