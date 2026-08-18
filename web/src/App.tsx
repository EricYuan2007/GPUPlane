import { useEffect, useState } from "react";
import { HashRouter, NavLink, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { clearToken, getToken, setToken } from "./api";
import { Dashboard } from "./pages/Dashboard";
import { Jobs } from "./pages/Jobs";
import { JobDetail } from "./pages/JobDetail";
import { RunDetail } from "./pages/RunDetail";
import { Runs } from "./pages/Runs";
import { Compare } from "./pages/Compare";
import { Nodes } from "./pages/Nodes";
import { Events } from "./pages/Events";
import { Experiments } from "./pages/Experiments";
import { ExperimentDetail } from "./pages/ExperimentDetail";

function Login() {
  const [value, setValue] = useState("");
  const nav = useNavigate();
  return (
    <div className="flex h-full items-center justify-center">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (value.trim()) {
            setToken(value.trim());
            nav("/", { replace: true });
            window.location.reload();
          }
        }}
        className="w-[380px] rounded-lg border border-[--color-border] bg-[--color-panel] p-6"
      >
        <div className="mb-1 text-lg font-semibold">GPU<span className="text-[--color-accent]">Plane</span></div>
        <div className="mb-4 text-xs text-[--color-dim]">
          enter an API token (see ~/.gpuctl/server.yaml on the server host)
        </div>
        <input
          autoFocus
          type="password"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="token"
          className="mb-3 w-full rounded border border-[--color-border] bg-black/30 px-3 py-2 mono text-sm outline-none focus:border-[--color-accent]"
        />
        <button className="w-full rounded bg-[--color-accent] py-2 text-sm font-semibold text-black hover:opacity-90">
          Connect
        </button>
      </form>
    </div>
  );
}

const NAV = [
  { to: "/", label: "Dashboard", icon: "◆", end: true },
  { to: "/runs", label: "Runs", icon: "▤" },
  { to: "/experiments", label: "Experiments", icon: "⚗" },
  { to: "/jobs", label: "Jobs", icon: "☰" },
  { to: "/nodes", label: "Nodes", icon: "▣" },
  { to: "/events", label: "Events", icon: "⚠" },
];

function Sidebar() {
  return (
    <aside className="fixed inset-y-0 left-0 flex w-56 flex-col border-r border-[--color-border] bg-[--color-panel]">
      <div className="px-4 py-4 text-sm font-bold tracking-wide">
        GPU<span className="text-[--color-accent]">Plane</span>
      </div>
      <nav className="flex flex-col gap-0.5 px-2">
        {NAV.map((n) => (
          <NavLink key={n.to} to={n.to} end={n.end as boolean | undefined}
            className={({ isActive }) =>
              `flex items-center gap-2.5 rounded-md px-3 py-1.5 text-sm ${isActive
                ? "bg-[--color-panel2] text-[--color-fg] font-medium"
                : "text-[--color-dim] hover:text-[--color-fg] hover:bg-[--color-panel2]/50"}`}>
            <span className="w-4 text-center text-xs">{n.icon}</span>
            {n.label}
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto border-t border-[--color-border-subtle] p-3">
        <div className="mono text-xs text-[--color-tertiary]">token …{getToken().slice(-6)}</div>
        <button
          onClick={() => { clearToken(); window.location.reload(); }}
          className="mt-1.5 text-xs text-[--color-dim] hover:text-[--color-fg]">
          logout
        </button>
      </div>
    </aside>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="h-full">
      <Sidebar />
      <main className="ml-56 h-full overflow-y-auto p-4">{children}</main>
    </div>
  );
}

export default function App() {
  const [authed, setAuthed] = useState(!!getToken());
  useEffect(() => {
    const on401 = () => setAuthed(false);
    window.addEventListener("gpuctl:unauthorized", on401);
    return () => window.removeEventListener("gpuctl:unauthorized", on401);
  }, []);

  if (!authed) {
    return (
      <HashRouter>
        <Login />
      </HashRouter>
    );
  }
  return (
    <HashRouter>
      <Shell>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/runs" element={<Runs />} />
          <Route path="/runs/:id" element={<RunDetail />} />
          <Route path="/compare" element={<Compare />} />
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/jobs/:id" element={<JobDetail />} />
          <Route path="/experiments" element={<Experiments />} />
          <Route path="/experiments/:id" element={<ExperimentDetail />} />
          <Route path="/nodes" element={<Nodes />} />
          <Route path="/events" element={<Events />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Shell>
    </HashRouter>
  );
}
