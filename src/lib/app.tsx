"use client";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, J } from "./api";

type Ctx = { user: J; workspaces: J[]; ws: J; setWs: (id: number) => void; reloadWorkspaces: () => Promise<void>; can: (scope: string) => boolean };
const AppCtx = createContext<Ctx | null>(null);
export const useApp = () => useContext(AppCtx)!;

/** Loads the signed-in user and workspaces; renders children only once both are known. */
export function AppProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<J | null>(null);
  const [workspaces, setWorkspaces] = useState<J[]>([]);
  const [wsId, setWsId] = useState<number | null>(null);
  const [error, setError] = useState("");

  const reloadWorkspaces = useCallback(async () => setWorkspaces(await api("/workspaces")), []);
  useEffect(() => {
    Promise.all([api("/auth/me"), api("/workspaces")])
      .then(([u, w]) => {
        setUser(u);
        setWorkspaces(w);
        const saved = Number(localStorage.getItem("ws"));
        setWsId(w.some((x: J) => x.id === saved) ? saved : w[0]?.id);
      })
      .catch((e) => setError(e.message));
  }, []);

  if (error) return <div className="min-h-screen grid place-items-center text-sm text-red-400 p-6">Could not reach the API: {error}</div>;
  const ws = workspaces.find((w) => w.id === wsId) || workspaces[0];
  if (!user || !ws) return <div className="min-h-screen grid place-items-center text-sm text-neutral-500">Loading workspace...</div>;
  const setWs = (id: number) => {
    localStorage.setItem("ws", String(id));
    setWsId(id);
  };
  return <AppCtx.Provider value={{ user, workspaces, ws, setWs, reloadWorkspaces, can: (s) => user.scopes.includes(s) }}>{children}</AppCtx.Provider>;
}
