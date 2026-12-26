import {
  BookOpen,
  CircleHelp,
  Compass,
  Cpu,
  History,
  House,
  Inbox as InboxIcon,
  LayoutGrid,
  MessageSquare,
  MonitorPlay,
  Package,
  ScrollText,
  Settings as SettingsIcon,
  Wrench,
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  BrowserRouter,
  NavLink,
  Route,
  Routes,
  useNavigate,
} from "react-router-dom";
import { useZoom } from "./hooks/useZoom";
import { API_BASE } from "./lib/api";
import Apps from "./pages/Apps";
import Chat from "./pages/Chat";
import Dashboard from "./pages/Dashboard";
import Gpu from "./pages/Gpu";
import Help from "./pages/Help";
import Inbox from "./pages/Inbox";
import Logging from "./pages/Logging";
import Models from "./pages/Models";
import Settings from "./pages/Settings";
import Setup from "./pages/Setup";
import Simulations from "./pages/Simulations";
import Skills from "./pages/Skills";
import Tools from "./pages/Tools";
import Viewport from "./pages/Viewport";

const navItems = [
  { to: "/", label: "Dashboard", icon: House },
  { to: "/setup", label: "Setup", icon: Compass },
  { to: "/live", label: "Live simulation", icon: MonitorPlay },
  { to: "/simulations", label: "One-shot jobs", icon: History },
  { to: "/gpu", label: "GPU", icon: Cpu },
  { to: "/models", label: "Models", icon: Package },
  { to: "/inbox", label: "Inbox", icon: InboxIcon },
  { to: "/tools", label: "Tools", icon: Wrench },
  { to: "/skills", label: "Skills", icon: BookOpen },
  { to: "/chat", label: "Chat", icon: MessageSquare },
  { to: "/apps", label: "Apps", icon: LayoutGrid },
  { to: "/logging", label: "Logging", icon: ScrollText },
  { to: "/settings", label: "Settings", icon: SettingsIcon },
  { to: "/help", label: "Help", icon: CircleHelp },
];

type BackendStatus = "unknown" | "ready" | "error";

interface GpuCard {
  available: boolean;
  memory_free_mib?: number;
  fits: boolean;
}

/** Free GPU memory at a glance; amber when Isaac Sim would not fit. Opens the GPU page. */
function GpuChip() {
  const [card, setCard] = useState<GpuCard | null>(null);

  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        const r = await fetch(`${API_BASE}/api/gpu/card`);
        if (!cancelled && r.ok) setCard(await r.json());
      } catch {
        if (!cancelled) setCard(null);
      }
    };
    poll();
    const iv = setInterval(poll, 15000);
    return () => {
      cancelled = true;
      clearInterval(iv);
    };
  }, []);

  if (!card?.available) return null;
  const free = ((card.memory_free_mib ?? 0) / 1024).toFixed(1);
  return (
    <NavLink
      to="/gpu"
      className={`mx-2 mb-4 px-3 py-2 rounded-lg border text-sm ${
        card.fits
          ? "border-slate-600 text-slate-200 hover:bg-slate-800"
          : "border-amber-500 bg-amber-950 text-amber-100 hover:bg-amber-900"
      }`}
      data-testid="gpu-chip"
      title={
        card.fits
          ? "Enough GPU memory for Isaac Sim"
          : "GPU too full for Isaac Sim. Open to make room."
      }
    >
      GPU: {free} GB free{card.fits ? "" : " - make room"}
    </NavLink>
  );
}

function Sidebar({
  backendStatus,
  zoomPct,
}: {
  backendStatus: BackendStatus;
  zoomPct: number;
}) {
  const dot =
    backendStatus === "ready"
      ? "bg-green-500"
      : backendStatus === "error"
        ? "bg-red-500"
        : "bg-slate-500";
  return (
    <nav className="w-56 min-h-screen bg-slate-900 border-r border-slate-700 p-4 flex flex-col">
      <div className="text-lg font-bold mb-1 px-2 text-cyan-400">Isaac MCP</div>
      <div className="flex items-center gap-2 px-2 mb-4 text-sm text-slate-300">
        <span
          className={`w-2 h-2 rounded-full ${dot}`}
          data-testid="backend-dot"
        />
        <span>
          {backendStatus === "ready"
            ? "Backend"
            : backendStatus === "error"
              ? "Backend down"
              : "Connecting..."}
        </span>
        <span className="ml-auto text-slate-400" data-testid="zoom-indicator">
          {zoomPct}%
        </span>
      </div>
      <GpuChip />
      <div className="flex flex-col gap-1">
        {navItems.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.to === "/"}
            className={({ isActive }) =>
              `flex items-center gap-3 px-3 py-2 rounded-lg text-sm transition-colors ${
                isActive
                  ? "bg-cyan-800 text-cyan-100"
                  : "text-slate-300 hover:bg-slate-800 hover:text-white"
              }`
            }
          >
            <item.icon size={17} aria-hidden="true" />
            <span>{item.label}</span>
          </NavLink>
        ))}
      </div>
    </nav>
  );
}

function Shell() {
  const [backendStatus, setBackendStatus] = useState<BackendStatus>("unknown");
  const { level, zoomIn, zoomOut, resetZoom } = useZoom();
  const navigate = useNavigate();

  useEffect(() => {
    let unlisten: (() => void) | null = null;
    (async () => {
      try {
        const { listen } = await import("@tauri-apps/api/event");
        unlisten = await listen<string>("backend-status", (event) => {
          setBackendStatus(event.payload === "ready" ? "ready" : "error");
        });
      } catch {
        // dev browser has no Tauri runtime; HTTP polling below covers it
      }
    })();
    return () => {
      unlisten?.();
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        const r = await fetch(`${API_BASE}/api/status`);
        if (!cancelled) setBackendStatus(r.ok ? "ready" : "error");
      } catch {
        if (!cancelled) setBackendStatus("error");
      }
    };
    poll();
    const iv = setInterval(poll, 15000);
    return () => {
      cancelled = true;
      clearInterval(iv);
    };
  }, []);

  useEffect(() => {
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      if (e.deltaY < 0) zoomIn();
      else zoomOut();
    };
    window.addEventListener("wheel", onWheel, { passive: false });
    return () => window.removeEventListener("wheel", onWheel);
  }, [zoomIn, zoomOut]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!e.ctrlKey || e.shiftKey || e.altKey || e.metaKey) return;
      if (e.key === "0") {
        e.preventDefault();
        resetZoom();
      } else if (e.key === "k" || e.key === "K") {
        e.preventDefault();
        navigate("/tools");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [resetZoom, navigate]);

  return (
    <div className="flex min-h-screen bg-slate-950">
      <Sidebar
        backendStatus={backendStatus}
        zoomPct={Math.round(level * 100)}
      />
      <main className="flex-1 p-6 overflow-auto">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/setup" element={<Setup />} />
          <Route path="/live" element={<Viewport />} />
          <Route path="/simulations" element={<Simulations />} />
          <Route path="/gpu" element={<Gpu />} />
          <Route path="/models" element={<Models />} />
          <Route path="/inbox" element={<Inbox />} />
          <Route path="/tools" element={<Tools />} />
          <Route path="/skills" element={<Skills />} />
          <Route path="/chat" element={<Chat />} />
          <Route path="/apps" element={<Apps />} />
          <Route path="/logging" element={<Logging />} />
          <Route path="/settings" element={<Settings />} />
          <Route path="/help" element={<Help />} />
        </Routes>
      </main>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Shell />
    </BrowserRouter>
  );
}
