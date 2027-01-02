"use client";
import { Copy, RotateCw, Send, Trash2, Webhook } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Spinner, Table, statusTone } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";

const LABELS: Record<string, string> = {
  "document.indexed": "A document was indexed",
  "document.failed": "A document could not be indexed",
  "document.deleted": "A document was deleted",
  "connector.synced": "A connector finished a sync",
  "watch.changed": "The answer to someone's standing question changed (which question, never what it says)",
};

/** Admins only: the endpoints of the organization's own systems, and how the last deliveries to each went. */
export function Webhooks() {
  const hooks = useLoad<J>("/admin/webhooks");
  const [url, setUrl] = useState("");
  const [events, setEvents] = useState<string[]>(["document.indexed"]);
  const [created, setCreated] = useState<J | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [log, setLog] = useState<J[] | null>(null);
  const [err, setErr] = useState("");
  const guard = async (fn: () => Promise<unknown>) => { setErr(""); try { await fn(); hooks.reload(); } catch (e) { setErr((e as Error).message); } };
  const show = async (id: number | null) => { setOpen(id); setLog(null); if (id !== null) await guard(async () => setLog(await api(`/admin/webhooks/${id}/deliveries`))); };
  return (
    <>
      <Card title="Webhooks">
        <p className="text-xs text-neutral-500 mb-4">Your own systems are told when something happens here: a signed POST to an address of yours, tried again for about eight hours when it fails. The body names the document or connector; it never carries document text.</p>
        <ErrorNote error={err || hooks.error} />
        <form className="grid md:grid-cols-3 gap-4 items-end" onSubmit={(e) => { e.preventDefault(); guard(async () => { setCreated(await api("/admin/webhooks", { body: { url, events } })); setUrl(""); }); }}>
          <Field label="Address"><Input required type="url" placeholder="https://example.com/hooks/rag" value={url} maxLength={1000} onChange={(e) => setUrl(e.target.value)} /></Field>
          <fieldset><legend className="text-xs text-neutral-400 mb-1.5">Tell it when</legend>
            <div className="space-y-1">{(hooks.data?.events || Object.keys(LABELS)).map((ev: string) => (
              <label key={ev} className="flex items-center gap-1.5 text-sm text-neutral-300">
                <input type="checkbox" checked={events.includes(ev)} onChange={(e) => setEvents(e.target.checked ? [...events, ev] : events.filter((x) => x !== ev))} />{LABELS[ev] || ev}</label>))}</div>
          </fieldset>
          <Button type="submit" disabled={!events.length}><Webhook className="w-4 h-4" />Add webhook</Button>
        </form>
        {created && (
          <div className="mt-4 border border-emerald-500/30 bg-emerald-500/5 rounded-lg p-3" role="status">
            <div className="text-xs text-emerald-300 mb-2">Copy this signing secret now; it cannot be shown again. Your receiver uses it to check that a delivery came from here.</div>
            <div className="flex gap-2"><code data-testid="webhook-secret" className="flex-1 text-xs bg-neutral-950 border border-neutral-800 rounded px-3 py-2 overflow-x-auto">{created.secret}</code>
              <Button small variant="ghost" onClick={() => navigator.clipboard.writeText(created.secret)}><Copy className="w-3.5 h-3.5" />Copy</Button></div>
          </div>
        )}
        <div className="mt-5">
          {hooks.loading ? <Spinner /> : (
            <Table head={["Address", "Events", "Last delivery", ""]} rows={(hooks.data?.webhooks || []).map((h: J) => [
              <code key="u" className="text-xs break-all">{h.url}</code>,
              <div key="e" className="flex flex-wrap gap-1">{h.events.map((ev: string) => <Badge key={ev}>{ev}</Badge>)}</div>,
              h.last_delivery ? <span key="l">{fmtDate(h.last_delivery)} <Badge tone={h.last_error ? "red" : "green"}>{h.last_error ? "failed" : "ok"}</Badge></span> : "never",
              <div key="a" className="flex gap-2 justify-end">
                <Button small variant="ghost" onClick={() => guard(async () => { await api(`/admin/webhooks/${h.id}/test`, { method: "POST" }); await show(h.id); })}><Send className="w-3.5 h-3.5" />Send test</Button>
                <Button small variant="ghost" aria-expanded={open === h.id} onClick={() => show(open === h.id ? null : h.id)}>Deliveries</Button>
                <Button small variant="danger" aria-label={`Remove webhook ${h.url}`} onClick={() => window.confirm(`Remove the webhook to ${h.url}? Deliveries still waiting are dropped.`) && guard(async () => { await api(`/admin/webhooks/${h.id}`, { method: "DELETE" }); if (open === h.id) setOpen(null); })}><Trash2 className="w-3.5 h-3.5" /></Button>
              </div>])}
              empty={<Empty title="No webhooks">Add an address above to be told about indexed, failed and deleted documents and finished syncs.</Empty>} />
          )}
        </div>
      </Card>
      {open !== null && (
        <Card title="Recent deliveries" action={<Button small variant="ghost" onClick={() => show(open)}><RotateCw className="w-3.5 h-3.5" />Refresh</Button>}>
          {!log ? <Spinner /> : (
            <Table head={["Sent", "Event", "Result", "Tries", ""]} rows={log.map((d) => [fmtDate(d.created), d.event,
              <span key="s"><Badge tone={statusTone(d.status === "delivered" ? "ready" : d.status === "pending" ? "queued" : "failed")}>{d.status}</Badge>{d.error && <span className="ml-2 text-xs text-neutral-500">{d.error}</span>}</span>,
              d.attempts,
              d.status === "failed" ? <Button key="r" small variant="ghost" onClick={() => guard(async () => { await api(`/admin/webhooks/${open}/deliveries/${d.id}/retry`, { method: "POST" }); await show(open); })}>Send again</Button> : ""])}
              empty={<Empty title="Nothing sent yet">Use Send test to try the address.</Empty>} />
          )}
        </Card>
      )}
    </>
  );
}
