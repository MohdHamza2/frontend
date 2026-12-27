/* eslint-disable @typescript-eslint/no-explicit-any */
"use client";
import { useCallback, useEffect, useRef, useState } from "react";

export type J = Record<string, any>;

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

const BASE = "/api/v1";
/** Seconds into a recording from a transcript passage's section ("at 0:12:30"), or null for any other section. */
export const atSeconds = (section?: string) => { const m = /^at (\d+):(\d\d):(\d\d)$/.exec(section || ""); return m ? +m[1] * 3600 + +m[2] * 60 + +m[3] : null; };

// A request sent just before a password change carries the session that the change replaced: it is refused although the
// person is still signed in. So a 401 is checked against the session as it is now before anybody is sent to sign in.
const signedIn = () => fetch(BASE + "/auth/me", { credentials: "same-origin" }).then((r) => r.ok, () => false);

async function fail(res: Response): Promise<never> {
  let msg = res.statusText || `HTTP ${res.status}`;
  try {
    const d = await res.json();
    msg = typeof d.detail === "string" ? d.detail : Array.isArray(d.detail) ? d.detail.map((x: J) => x.msg).join("; ") : msg;
  } catch {}
  if (res.status === 401 && !window.location.pathname.startsWith("/login") && !(await signedIn())) window.location.href = "/login";
  throw new ApiError(res.status, msg);
}

export async function api<T = any>(path: string, opts: { method?: string; body?: unknown; form?: FormData } = {}): Promise<T> {
  const send = () => fetch(BASE + path, {
    method: opts.method || (opts.body !== undefined || opts.form ? "POST" : "GET"),
    credentials: "same-origin",
    headers: opts.body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: opts.form ?? (opts.body !== undefined ? JSON.stringify(opts.body) : undefined),
  });
  let res = await send();
  if (res.status === 401 && !path.startsWith("/auth/") && (await signedIn())) res = await send();  // refused, so not carried out: safe to send again with the new session
  if (!res.ok) await fail(res);
  return res.json();
}

/** POST and read an NDJSON stream, one event per line (lines may be split across network chunks). */
export async function stream(path: string, body: unknown, onEvent: (e: J) => void, signal?: AbortSignal) {
  const res = await fetch(BASE + path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
  if (!res.ok || !res.body) await fail(res);
  const reader = res.body!.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await reader.read();
    buf += dec.decode(value, { stream: !done });
    const lines = buf.split("\n");
    buf = lines.pop() || "";
    for (const line of lines) if (line.trim()) onEvent(JSON.parse(line));
    if (done) break;
  }
  if (buf.trim()) onEvent(JSON.parse(buf));
}

/** Load data for a view: { data, error, loading, reload }. `every` re-polls in ms while `poll(data)` is true. */
export function useLoad<T = any>(path: string | null, every = 0, poll: (d: T) => boolean = () => true) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState<string | null>(null);  // the path whose first answer has arrived
  const loading = !!path && loaded !== path;
  const pollRef = useRef(poll);
  useEffect(() => {
    pollRef.current = poll;
  });
  const reload = useCallback(() => {
    if (!path) return Promise.resolve();
    return api<T>(path)
      .then((d) => {
        setData(d);
        setError("");
      }, (e) => setError((e as Error).message))
      .finally(() => setLoaded(path));
  }, [path]);
  useEffect(() => {
    reload();
  }, [reload]);
  useEffect(() => {
    if (!every || !data || !pollRef.current(data)) return;
    const t = setTimeout(reload, every);
    return () => clearTimeout(t);
  }, [every, data, reload]);
  return { data, error, loading, reload, setData };
}

export const fmtDate = (s?: string) => (s ? new Date(s).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "-");
export const fmtBytes = (n: number) => (n > 1e6 ? `${(n / 1e6).toFixed(1)}\u00a0MB` : n > 1e3 ? `${(n / 1e3).toFixed(0)}\u00a0KB` : `${n}\u00a0B`);
export const fmtMs = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)} s` : `${n} ms`);
