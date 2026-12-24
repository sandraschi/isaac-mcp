import { useCallback, useEffect, useState } from "react";
import { API_BASE } from "../lib/api";

interface Holder {
  pid: number;
  name: string;
  label: string;
  memory_mib: number;
  kind: "app" | "ollama" | "lmstudio" | "system" | "isaac";
  can_end: boolean;
  why_not: string;
  command: string;
}

interface LoadedModel {
  name: string;
  vram_mib: number;
  expires_at?: string;
}

interface GpuReport {
  success: boolean;
  available: boolean;
  note?: string;
  name?: string;
  utilization?: number;
  temperature?: number;
  memory_used_mib?: number;
  memory_total_mib?: number;
  memory_free_mib?: number;
  need_mib: number;
  fits: boolean;
  reclaimable_mib?: number;
  fits_after_unload?: boolean;
  holders: Holder[];
  ollama_models: LoadedModel[];
  lmstudio_models: LoadedModel[];
}

interface FreeReport {
  success: boolean;
  error?: string;
  unloaded?: string[];
  unload_failed?: string[];
  ended?: number[];
  refused?: { pid: number; reason: string }[];
  freed_mib?: number;
  fits?: boolean;
}

const TARGETS = [
  { mib: 8000, label: "Small scene (8 GB)" },
  { mib: 14000, label: "Training or cameras (14 GB)" },
  { mib: 20000, label: "Many environments, RTX (20 GB)" },
];

const KIND_LABEL: Record<Holder["kind"], string> = {
  app: "App",
  ollama: "Ollama",
  lmstudio: "LM Studio",
  system: "System",
  isaac: "Isaac",
};

function gb(mib?: number): string {
  return mib === undefined ? "?" : `${(mib / 1024).toFixed(1)} GB`;
}

export default function Gpu() {
  const [report, setReport] = useState<GpuReport | null>(null);
  const [need, setNeed] = useState(8000);
  const [picked, setPicked] = useState<number[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState("");
  const [outcome, setOutcome] = useState<FreeReport | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API_BASE}/api/gpu?need_mib=${need}`);
      if (!r.ok) throw new Error("backend answered with an error");
      const data: GpuReport = await r.json();
      setReport(data);
      setFailed("");
      // Drop picks for programs that have gone since the last look.
      const alive = new Set((data.holders || []).map((h) => h.pid));
      setPicked((p) => p.filter((pid) => alive.has(pid)));
    } catch (e) {
      setFailed(String(e));
    }
  }, [need]);

  useEffect(() => {
    load();
    const iv = setInterval(load, 10000);
    return () => clearInterval(iv);
  }, [load]);

  const kick = async (unloadModels: boolean, endPids: number[]) => {
    setBusy(true);
    setOutcome(null);
    try {
      const r = await fetch(`${API_BASE}/api/gpu/free`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          unload_models: unloadModels,
          end_pids: endPids,
          need_mib: need,
        }),
      });
      setOutcome(await r.json());
      setPicked([]);
    } catch (e) {
      setOutcome({ success: false, error: String(e) });
    } finally {
      setBusy(false);
      setConfirming(false);
      load();
    }
  };

  const toggle = (pid: number) =>
    setPicked((p) =>
      p.includes(pid) ? p.filter((x) => x !== pid) : [...p, pid],
    );

  if (failed && !report) {
    return (
      <div data-testid="gpu-page">
        <h1 className="text-2xl font-bold mb-6">GPU</h1>
        <div
          className="bg-slate-800 rounded-xl p-5 border border-red-700"
          data-testid="gpu-error"
        >
          <p className="text-sm text-red-200 mb-3">
            Could not read the GPU: {failed}
          </p>
          <button
            type="button"
            onClick={load}
            className="bg-slate-700 hover:bg-slate-600 text-sm px-4 py-2 rounded-lg border border-slate-600"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  if (!report) {
    return (
      <div data-testid="gpu-page">
        <h1 className="text-2xl font-bold mb-6">GPU</h1>
        <p
          className="text-sm text-slate-300 animate-pulse"
          data-testid="gpu-loading"
        >
          Reading the GPU...
        </p>
      </div>
    );
  }

  if (!report.available) {
    return (
      <div data-testid="gpu-page">
        <h1 className="text-2xl font-bold mb-6">GPU</h1>
        <div
          className="bg-slate-800 rounded-xl p-5 border border-amber-600 text-sm text-amber-100"
          data-testid="gpu-absent"
        >
          {report.note || "No NVIDIA GPU found."} Isaac Sim needs an NVIDIA RTX
          card.
        </div>
      </div>
    );
  }

  const used = report.memory_used_mib ?? 0;
  const total = report.memory_total_mib ?? 1;
  const usedPct = Math.min(100, Math.round((used / total) * 100));
  const needPct = Math.min(100, Math.round((need / total) * 100));
  const models = [
    ...report.ollama_models.map((m) => ({ ...m, app: "Ollama" })),
    ...report.lmstudio_models.map((m) => ({ ...m, app: "LM Studio" })),
  ];
  const verdict = report.fits
    ? {
        text: "Isaac Sim fits",
        tone: "bg-green-900 text-green-100 border-green-600",
      }
    : report.fits_after_unload
      ? {
          text: "Fits after unloading the models below",
          tone: "bg-amber-900 text-amber-100 border-amber-500",
        }
      : {
          text: "Does not fit: close programs below",
          tone: "bg-red-900 text-red-100 border-red-500",
        };
  const pickedHolders = report.holders.filter((h) => picked.includes(h.pid));

  return (
    <div data-testid="gpu-page">
      <h1 className="text-2xl font-bold mb-2">GPU</h1>
      <p className="text-sm text-slate-300 mb-6 max-w-3xl">
        Isaac Sim simulates and renders on the graphics card and wants most of
        it. Other programs holding memory make it crash or crawl. See who is on
        the card and kick them out before you start.
      </p>

      <div className="bg-slate-800 rounded-xl p-5 border border-slate-700 mb-6">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div>
            <div className="text-lg font-semibold" data-testid="gpu-name">
              {report.name}
            </div>
            <div className="text-sm text-slate-300">
              {report.utilization ?? "?"}% busy, {report.temperature ?? "?"} C
            </div>
          </div>
          <span
            className={`px-3 py-1 rounded-lg border text-sm font-medium ${verdict.tone}`}
            data-testid="gpu-verdict"
          >
            {verdict.text}
          </span>
        </div>

        <div
          className="relative h-6 bg-slate-950 rounded-lg overflow-hidden border border-slate-600"
          role="img"
          aria-label={`${gb(used)} of ${gb(total)} in use`}
        >
          <div
            className={`h-full ${report.fits ? "bg-cyan-600" : "bg-amber-600"}`}
            style={{ width: `${usedPct}%` }}
            data-testid="gpu-bar"
          />
          <div
            className="absolute top-0 h-full border-l-2 border-white"
            style={{ left: `${100 - needPct}%` }}
            title="Memory use must stay left of this line for Isaac to fit"
          />
        </div>
        <div className="flex flex-wrap justify-between text-sm text-slate-200 mt-2">
          <span data-testid="gpu-used">
            {gb(used)} of {gb(total)} in use
          </span>
          <span data-testid="gpu-free">
            {gb(report.memory_free_mib)} free, {gb(need)} needed
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3 mt-4">
          <label className="text-sm text-slate-200" htmlFor="gpu-target">
            Make room for
          </label>
          <select
            id="gpu-target"
            className="bg-slate-700 border border-slate-600 rounded-lg px-3 py-2 text-sm"
            value={need}
            onChange={(e) => setNeed(Number(e.target.value))}
            data-testid="gpu-target"
          >
            {TARGETS.map((t) => (
              <option key={t.mib} value={t.mib}>
                {t.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={load}
            className="bg-slate-700 hover:bg-slate-600 text-sm px-4 py-2 rounded-lg border border-slate-600"
          >
            Refresh
          </button>
        </div>
      </div>

      {outcome && (
        <div
          className={`rounded-xl p-4 border mb-6 text-sm ${outcome.success ? "bg-green-950 border-green-600 text-green-100" : "bg-amber-950 border-amber-500 text-amber-100"}`}
          data-testid="gpu-outcome"
        >
          {outcome.error ? (
            <p>Nothing was freed: {outcome.error}</p>
          ) : (
            <>
              <p className="font-medium">
                Freed {gb(outcome.freed_mib)}.{" "}
                {outcome.fits ? "Isaac Sim fits now." : "Still not enough."}
              </p>
              {(outcome.unloaded?.length ?? 0) > 0 && (
                <p>Unloaded: {outcome.unloaded?.join(", ")}</p>
              )}
              {(outcome.ended?.length ?? 0) > 0 && (
                <p>Closed pids: {outcome.ended?.join(", ")}</p>
              )}
              {(outcome.unload_failed?.length ?? 0) > 0 && (
                <p>Could not unload: {outcome.unload_failed?.join(", ")}</p>
              )}
              {outcome.refused?.map((r) => (
                <p key={r.pid}>
                  Refused pid {r.pid}: {r.reason}
                </p>
              ))}
            </>
          )}
        </div>
      )}

      <div className="bg-slate-800 rounded-xl border border-slate-700 mb-6">
        <div className="flex flex-wrap items-center justify-between gap-3 p-4 border-b border-slate-700">
          <div>
            <h2 className="text-lg font-semibold">Loaded AI models</h2>
            <p className="text-sm text-slate-300">
              Unloading keeps Ollama and LM Studio running. A model loads again
              the next time something asks for it.
            </p>
          </div>
          <button
            type="button"
            disabled={busy || models.length === 0}
            onClick={() => kick(true, [])}
            className="bg-cyan-700 hover:bg-cyan-600 disabled:opacity-40 text-white px-4 py-2 rounded-lg text-sm font-medium"
            data-testid="gpu-unload"
          >
            {busy
              ? "Working..."
              : `Unload models (${gb(report.reclaimable_mib)})`}
          </button>
        </div>
        {models.length === 0 ? (
          <div
            className="p-4 text-sm text-slate-300"
            data-testid="gpu-models-empty"
          >
            No models loaded in Ollama or LM Studio.
          </div>
        ) : (
          <div className="divide-y divide-slate-700" data-testid="gpu-models">
            {models.map((m) => (
              <div
                key={`${m.app}:${m.name}`}
                className="p-4 flex flex-wrap items-center justify-between gap-2 text-sm"
              >
                <div>
                  <span className="font-medium">{m.name}</span>
                  <span className="text-slate-300 ml-2">{m.app}</span>
                </div>
                <div className="text-slate-200">
                  {gb(m.vram_mib)}
                  {m.expires_at && (
                    <span className="text-slate-300 ml-3">
                      drops by itself at{" "}
                      {new Date(m.expires_at).toLocaleTimeString()}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="bg-slate-800 rounded-xl border border-slate-700">
        <div className="flex flex-wrap items-center justify-between gap-3 p-4 border-b border-slate-700">
          <div>
            <h2 className="text-lg font-semibold">
              Programs on the card ({report.holders.length})
            </h2>
            <p className="text-sm text-slate-300">
              Tick the ones to close. Closing does not save their work. System
              programs and Isaac itself cannot be picked.
            </p>
          </div>
          <button
            type="button"
            disabled={busy || picked.length === 0}
            onClick={() => setConfirming(true)}
            className="bg-red-700 hover:bg-red-600 disabled:opacity-40 text-white px-4 py-2 rounded-lg text-sm font-medium"
            data-testid="gpu-end"
          >
            Close selected ({picked.length})
          </button>
        </div>
        {report.holders.length === 0 ? (
          <div
            className="p-4 text-sm text-slate-300"
            data-testid="gpu-holders-empty"
          >
            {report.note || "Nothing holds more than 100 MB."}
          </div>
        ) : (
          <div className="divide-y divide-slate-700" data-testid="gpu-holders">
            {report.holders.map((h) => (
              <label
                key={h.pid}
                className={`p-4 flex items-center gap-3 text-sm ${h.can_end ? "cursor-pointer hover:bg-slate-700" : ""}`}
                title={h.command}
              >
                <input
                  type="checkbox"
                  className="w-4 h-4"
                  disabled={!h.can_end || busy}
                  checked={picked.includes(h.pid)}
                  onChange={() => toggle(h.pid)}
                  aria-label={`Close ${h.label}`}
                />
                <span className="flex-1 min-w-0">
                  <span className="font-medium">{h.label}</span>
                  <span className="text-slate-300 ml-2">pid {h.pid}</span>
                  {!h.can_end && (
                    <span className="text-slate-300 ml-2">({h.why_not})</span>
                  )}
                </span>
                <span className="px-2 py-0.5 rounded bg-slate-700 text-slate-100">
                  {KIND_LABEL[h.kind]}
                </span>
                <span className="w-20 text-right text-slate-100">
                  {gb(h.memory_mib)}
                </span>
              </label>
            ))}
          </div>
        )}
      </div>

      {confirming && (
        <div
          className="fixed inset-0 bg-black/70 flex items-center justify-center p-4 z-50"
          role="dialog"
          aria-modal="true"
          aria-labelledby="gpu-confirm-title"
          data-testid="gpu-confirm"
        >
          <div className="bg-slate-900 border border-red-600 rounded-xl p-6 max-w-lg w-full">
            <h2 id="gpu-confirm-title" className="text-lg font-semibold mb-2">
              Close {pickedHolders.length} program
              {pickedHolders.length === 1 ? "" : "s"}?
            </h2>
            <p className="text-sm text-slate-200 mb-3">
              They are closed at once, without saving:
            </p>
            <ul className="text-sm text-slate-100 mb-5 list-disc pl-5">
              {pickedHolders.map((h) => (
                <li key={h.pid}>
                  {h.label} ({gb(h.memory_mib)})
                </li>
              ))}
            </ul>
            <div className="flex justify-end gap-3">
              <button
                type="button"
                onClick={() => setConfirming(false)}
                className="bg-slate-700 hover:bg-slate-600 text-sm px-4 py-2 rounded-lg border border-slate-600"
                data-testid="gpu-confirm-cancel"
              >
                Keep them
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => kick(false, picked)}
                className="bg-red-700 hover:bg-red-600 disabled:opacity-40 text-white text-sm px-4 py-2 rounded-lg font-medium"
                data-testid="gpu-confirm-ok"
              >
                {busy ? "Closing..." : "Close them"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
