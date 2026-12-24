"use client";
import { Link2, Plug, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Spinner, statusTone, Table, Textarea, Toggle } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const OAUTH_ERRORS: Record<string, string> = {
  sign_in_expired: "The sign-in took too long or was started in another browser. Use Connect again.",
  refused: "The service did not grant access.",
  exchange_failed: "The service refused the sign-in code. Check the client ID and secret.",
  no_refresh_token: "The service gave no long-lived access. Check that offline access is allowed for the app.",
};

export default function Connectors() {
  const { ws, user } = useApp();
  const kinds = useLoad<J[]>("/connectors/kinds");
  const list = useLoad<J[]>("/connectors");
  const [kind, setKind] = useState("website");
  const [name, setName] = useState("");
  const [values, setValues] = useState<J>({});
  const [interval, setIntervalMin] = useState(0);
  const [perms, setPerms] = useState(false);
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const admin = user.scopes.includes("admin");
  // the service sends the browser back here after a sign-in, with the outcome in the address; read after hydration, as on the login page
  const back = new URLSearchParams(useSyncExternalStore(() => () => {}, () => window.location.search, () => ""));
  const backErr = back.get("error") ? OAUTH_ERRORS[back.get("error")!] || "The sign-in did not complete." : "";
  const backNote = back.get("connected") ? "Connected. Run a sync to bring the documents in." : "";
  // a running sync changes on its own: keep the list fresh while one is going
  const syncing = (list.data || []).some((c) => c.status === "syncing" || c.status === "queued");
  const reload = list.reload;
  useEffect(() => {
    if (!syncing) return;
    const t = setInterval(reload, 3000);
    return () => clearInterval(t);
  }, [syncing, reload]);
  const guard = async (fn: () => Promise<unknown>) => { setErr(""); setNote(""); try { await fn(); list.reload(); } catch (e) { setErr((e as Error).message); } };
  const def = (kinds.data || []).find((k) => k.kind === kind);
  if (!admin) return <Page title="Connectors"><Empty title="Admins only">Connectors bring documents in from other systems and are set up by an organization admin.</Empty></Page>;
  return (
    <Page title="Connectors" sub="Keep a workspace in step with a website, a database, a cloud drive or a wiki. A sync fetches what changed and removes what was deleted at the source.">
      <ErrorNote error={err || backErr || kinds.error || list.error} />
      {(note || backNote) && <div role="status" className="text-sm text-emerald-300 border border-emerald-500/30 bg-emerald-500/5 rounded-lg px-3 py-2">{note || backNote}</div>}
      <Card title={`Add a connector to ${ws.name}`}>
        {kinds.loading ? <Spinner /> : (
          <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); guard(async () => {
            await api("/connectors", { body: { kind, name, workspace_id: ws.id, config: values, interval_minutes: interval, sync_permissions: perms && !!def?.permissions } });
            setName(""); setValues({});
          }); }}>
            <div className="grid md:grid-cols-3 gap-4">
              <Field label="Source"><Select value={kind} onChange={(e) => { setKind(e.target.value); setValues({}); }}>{(kinds.data || []).map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}</Select></Field>
              <Field label="Name"><Input required maxLength={200} value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Policies site" /></Field>
              <Field label="Sync every (minutes)" hint="0 = only when you press Sync"><Input type="number" min={0} max={10080} value={interval} onChange={(e) => setIntervalMin(Number(e.target.value))} /></Field>
            </div>
            <div className="grid md:grid-cols-2 gap-4">
              {(def?.fields || []).map((f: J) => (
                <Field key={f.key} label={f.label}>
                  {f.key === "queries"
                    ? <Textarea rows={3} value={values[f.key] || ""} onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} placeholder="orders: SELECT id, customer, total FROM orders" />
                    : <Input type={f.secret ? "password" : "text"} autoComplete="off" value={values[f.key] || ""} onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} />}
                </Field>
              ))}
            </div>
            {def?.permissions && <Toggle label="Copy who can read each file from the source" hint="Matched by email to accounts here. A file whose readers the source does not name is for admins only; one open to anyone with the link is for the whole organization." checked={perms} onChange={setPerms} />}
            <Button type="submit"><Plug className="w-4 h-4" />Add connector</Button>
            {def?.oauth && <p className="text-[11px] text-neutral-500">After adding it, use Connect to sign in to the service. The redirect address to register with the service is {typeof window === "undefined" ? "" : window.location.origin}/api/v1/connectors/oauth/callback</p>}
          </form>
        )}
      </Card>
      <Card title="Connectors">
        {list.loading ? <Spinner /> : (
          <Table head={["Name", "Source", "Status", "Last sync", "Result", ""]} rows={(list.data || []).map((c) => [
            c.name, (kinds.data || []).find((k) => k.kind === c.kind)?.label || c.kind,
            <div key="s" className="space-y-1"><Badge tone={c.connected ? statusTone(c.status === "idle" ? "ok" : c.status === "error" ? "error" : "processing") : "amber"}>{c.connected ? c.status : "not connected"}</Badge>
              {c.error && <div className="text-[11px] text-red-300 max-w-xs">{c.error}</div>}</div>,
            fmtDate(c.last_sync),
            <div key="r" className="text-xs text-neutral-400">{c.stats?.listed !== undefined ? `${c.stats.added} new, ${c.stats.updated} changed, ${c.stats.deleted} removed, ${c.stats.failed} failed` : "Never synced"}
              {c.stats?.errors?.length > 0 && <details className="mt-1"><summary className="cursor-pointer text-amber-300">{c.stats.errors.length} problem(s)</summary><ul className="list-disc pl-4">{c.stats.errors.map((x: string) => <li key={x}>{x}</li>)}</ul></details>}</div>,
            <div key="a" className="flex gap-2 justify-end">
              {c.oauth && <Button small variant="ghost" onClick={() => guard(async () => { window.location.assign((await api(`/connectors/${c.id}/oauth/start`, { method: "POST" })).url); })}><Link2 className="w-3.5 h-3.5" />{c.connected ? "Reconnect" : "Connect"}</Button>}
              <Button small variant="ghost" disabled={!c.connected || c.status === "syncing" || c.status === "queued"} onClick={() => guard(() => api(`/connectors/${c.id}/sync`, { method: "POST" }))}><RefreshCw className="w-3.5 h-3.5" />Sync</Button>
              {c.error?.includes("Nothing was deleted") && <Button small variant="danger" onClick={() => window.confirm("Sync and delete the documents the source no longer lists? This cannot be undone.") && guard(() => api(`/connectors/${c.id}/sync?allow_mass_delete=true`, { method: "POST" }))}>Sync and delete</Button>}
              <Button small variant="danger" aria-label={`Delete ${c.name}`} onClick={() => window.confirm(`Delete ${c.name} and every document it brought in? This cannot be undone.`) && guard(() => api(`/connectors/${c.id}`, { method: "DELETE" }))}><Trash2 className="w-3.5 h-3.5" /></Button>
            </div>,
          ])} empty={<Empty title="No connectors yet">Add one above.</Empty>} />
        )}
      </Card>
    </Page>
  );
}
