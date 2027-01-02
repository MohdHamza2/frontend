"use client";
import { Activity, BarChart3, BellRing, Bot, FlaskConical, GitCompare, Fingerprint, HeartPulse, KeyRound, LayoutDashboard, Library, LogOut, MessageSquare, Plug, Search, Settings, ShieldAlert, ShieldCheck, Table2, Telescope } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { api } from "@/lib/api";
import { useApp } from "@/lib/app";
import { cx } from "./ui";

const NAV = [
  ["Overview", [["/", "Dashboard", LayoutDashboard], ["/knowledge", "Knowledge base", Library]]],
  ["Ask", [["/chat", "Chat", MessageSquare], ["/research", "Research", Telescope], ["/compare", "Compare", GitCompare], ["/search", "Search explorer", Search], ["/grid", "Document grid", Table2], ["/watches", "Standing questions", BellRing]]],
  ["Quality", [["/evals", "Evaluation studio", FlaskConical], ["/analytics", "Analytics", BarChart3], ["/traces", "Traces", Activity], ["/knowledge-health", "Knowledge health", HeartPulse, "admin"]]],
  ["Manage", [["/settings", "Models & retrieval", Settings], ["/integrations", "Integrations", KeyRound], ["/connectors", "Connectors", Plug, "admin"], ["/identity", "Identity", Fingerprint, "admin"], ["/governance", "Governance", ShieldAlert, "admin"], ["/admin", "Admin & security", ShieldCheck, "admin"]]],
] as const;

export function Shell({ children }: { children: React.ReactNode }) {
  const { user, workspaces, ws, setWs, can } = useApp();
  const path = usePathname();
  // every page has its own title: it is what a screen reader says on arrival and what a tab list shows
  const at = (href: string) => path === href || (href !== "/" && path.startsWith(href + "/"));  // whole segments: /knowledge-health is not under /knowledge
  const here = NAV.flatMap(([, items]) => items.map((i) => [i[0], i[1]] as const)).find(([href]) => at(href))?.[1]
    ?? (at("/documents") ? "Document" : "");
  useEffect(() => { document.title = here ? `${here} · LexiScan` : "LexiScan"; }, [here]);
  const logout = async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => {});
    window.location.href = "/login";
  };
  return (
    <div className="flex h-screen bg-neutral-950 text-neutral-200 overflow-hidden selection:bg-indigo-500/30">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:z-50 focus:top-2 focus:left-2 focus:bg-indigo-600 focus:text-white focus:px-3 focus:py-2 focus:rounded-lg">Skip to content</a>
      <aside className="w-64 bg-neutral-900 border-r border-neutral-800 flex flex-col shrink-0">
        <div className="p-5 border-b border-neutral-800">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 bg-indigo-500/10 rounded-lg flex items-center justify-center shrink-0"><Bot className="w-5 h-5 text-indigo-400" /></div>
            <div className="min-w-0">
              <div className="font-semibold text-neutral-100 tracking-tight">LexiScan</div>
              <div className="text-[11px] text-neutral-500 truncate">{user.org.name}</div>
            </div>
          </div>
          <label className="block mt-4">
            <span className="sr-only">Workspace</span>
            <select value={ws.id} onChange={(e) => setWs(Number(e.target.value))}
              className="w-full bg-neutral-950 border border-neutral-800 rounded-lg px-2.5 py-1.5 text-xs text-neutral-200 focus:outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/40">
              {workspaces.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
            </select>
          </label>
        </div>
        <nav className="flex-1 overflow-y-auto custom-scrollbar p-3 space-y-4">
          {NAV.map(([group, items]) => (
            <div key={group}>
              <div className="px-3 mb-1 text-[10px] font-semibold uppercase tracking-widest text-neutral-500">{group}</div>
              {items.filter((i) => !i[3] || can(i[3])).map(([href, label, Icon]) => {
                const active = at(href);
                return (
                  <Link key={href} href={href} aria-current={active ? "page" : undefined}
                    className={cx("flex items-center gap-3 px-3 py-2 rounded-lg text-sm transition-colors", active ? "bg-indigo-500/10 text-indigo-300 font-medium" : "text-neutral-400 hover:bg-neutral-800 hover:text-neutral-200")}>
                    <Icon className="w-4 h-4 shrink-0" />{label}
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="p-3 border-t border-neutral-800">
          <div className="px-3 py-2 text-xs">
            <div className="text-neutral-200 truncate">{user.username}</div>
            <div className="text-neutral-500 truncate">{user.role} · {user.department}</div>
          </div>
          <button onClick={logout} className="w-full flex items-center gap-3 px-3 py-2 rounded-lg text-sm text-neutral-400 hover:bg-red-500/10 hover:text-red-400 transition-colors">
            <LogOut className="w-4 h-4" />Sign out
          </button>
        </div>
      </aside>
      {/* keyed by workspace: switching it remounts the page, so no selection or conversation carries across */}
      <main key={ws.id} id="main" tabIndex={-1} className="flex-1 overflow-y-auto custom-scrollbar focus:outline-none">{children}</main>
    </div>
  );
}
