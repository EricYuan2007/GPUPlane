import { useEffect, useState } from "react";
import { HashRouter, NavLink, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { clearToken, getToken, setToken } from "./api";
import { Dashboard } from "./pages/Dashboard";
import { Jobs } from "./pages/Jobs";
import { JobDetail } from "./pages/JobDetail";
import { RunDetail } from "./pages/RunDetail";
import { Nodes } from "./pages/Nodes";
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
        <div className="mb-1 text-lg font-semibold">GPUPlane</div>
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
  { to: "/", label: "Dashboard", end: true },
  { to: "/jobs", label: "Jobs" },
  { to: "/experiments", label: "Experiments" },
  { to: "/nodes", label: "Nodes" },
];

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-4 border-b border-[--color-border] bg-[--color-panel] px-4 py-2">
        <span className="text-sm font-bold tracking-wide">GPU<span className="text-[--color-accent]">Plane</span></span>
        <nav className="flex gap-1 text-sm">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end as boolean | undefined}
              className={({ isActive }) =>
                `rounded px-2.5 py-1 ${isActive ? "bg-[--color-panel2] text-[--color-fg]" : "text-[--color-dim] hover:text-[--color-fg]"}`}>
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="flex-1" />
        <span className="mono text-[11px] text-[--color-dim]">token …{getToken().slice(-6)}</span>
        <button
          onClick={() => { clearToken(); window.location.reload(); }}
          className="rounded border border-[--color-border] px-2 py-1 text-xs text-[--color-dim] hover:text-[--color-fg]">
          logout
        </button>
      </header>
      <main className="flex-1 overflow-y-auto p-4">{children}</main>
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
          <Route path="/jobs" element={<Jobs />} />
          <Route path="/jobs/:id" element={<JobDetail />} />
          <Route path="/runs/:id" element={<RunDetail />} />
          <Route path="/experiments" element={<Experiments />} />
          <Route path="/experiments/:id" element={<ExperimentDetail />} />
          <Route path="/nodes" element={<Nodes />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Shell>
    </HashRouter>
  );
}
