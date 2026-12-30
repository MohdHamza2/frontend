"use client";
import { Copy, KeyRound, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Spinner, Table } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";
import { Webhooks } from "./Webhooks";

const SCOPES = ["read", "query", "write", "admin"];

export default function Integrations() {
  const { user, ws } = useApp();
  const keys = useLoad<J[]>("/apikeys");
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState(["read", "query"]);
  const [created, setCreated] = useState<J | null>(null);
  const [err, setErr] = useState("");
  const origin = typeof window === "undefined" ? "" : window.location.origin;  // only rendered client-side, after sign-in
  const guard = async (fn: () => Promise<unknown>) => { setErr(""); try { await fn(); keys.reload(); } catch (e) { setErr((e as Error).message); } };
  const base = `${origin}/api/v1`;
  const key = created?.key || "rk_your_key";
  const snippets: [string, string][] = [
    ["Ask a question (NDJSON stream)", `curl -N ${base}/chat/ask -H "X-API-Key: ${key}" -H "Content-Type: application/json" -d '{"query": "What is the leave policy?", "workspace_id": ${ws.id}}'`],
    ["Upload a document (needs write)", `curl ${base}/documents/upload-doc -H "X-API-Key: ${key}" -F "file=@report.pdf" -F "workspace_id=${ws.id}"`],
    ["Retrieve without generating", `curl ${base}/search/explore -H "X-API-Key: ${key}" -H "Content-Type: application/json" -d '{"query": "termination notice", "workspace_id": ${ws.id}}'`],
    ["Connect an AI agent over MCP (tools: search, ask)", `{"mcpServers": {"lexiscan": {"type": "http", "url": "${base}/mcp", "headers": {"X-API-Key": "${key}"}}}}`],
  ];
  return (
    <Page title="Integrations and API keys" sub="Call the platform from scripts and other systems. Interactive API reference: /docs on the backend.">
      <ErrorNote error={err || keys.error} />
      <Card title="Create an API key">
        <form className="grid md:grid-cols-3 gap-4 items-end" onSubmit={(e) => { e.preventDefault(); guard(async () => { setCreated(await api("/apikeys", { body: { name, scopes } })); setName(""); }); }}>
          <Field label="Name"><Input required placeholder="e.g. nightly sync" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} /></Field>
          <fieldset><legend className="text-xs text-neutral-400 mb-1.5">Scopes</legend>
            <div className="flex flex-wrap gap-3">{SCOPES.map((s) => (
              <label key={s} className={`flex items-center gap-1.5 text-sm ${user.scopes.includes(s) ? "text-neutral-300" : "text-neutral-500"}`}>
                <input type="checkbox" disabled={!user.scopes.includes(s)} checked={scopes.includes(s)} onChange={(e) => setScopes(e.target.checked ? [...scopes, s] : scopes.filter((x) => x !== s))} />{s}</label>))}</div>
          </fieldset>
          <Button type="submit" disabled={!scopes.length}><KeyRound className="w-4 h-4" />Create key</Button>
        </form>
        <p className="text-[11px] text-neutral-500 mt-3">A key acts as you, limited to the scopes ticked, and never gets more access than your role has. Document permissions still apply.</p>
        {created && (
          <div className="mt-4 border border-emerald-500/30 bg-emerald-500/5 rounded-lg p-3" role="status">
            <div className="text-xs text-emerald-300 mb-2">Copy this key now. Only its hash is stored, so it cannot be shown again.</div>
            <div className="flex gap-2"><code className="flex-1 text-xs bg-neutral-950 border border-neutral-800 rounded px-3 py-2 overflow-x-auto">{created.key}</code>
              <Button small variant="ghost" onClick={() => navigator.clipboard.writeText(created.key)}><Copy className="w-3.5 h-3.5" />Copy</Button></div>
          </div>
        )}
      </Card>
      <Card title="Active keys">
        {keys.loading ? <Spinner /> : (
          <Table head={["Name", "Prefix", "Scopes", "Created", "Last used", ""]} rows={(keys.data || []).map((k) => [k.name, <code key="p">{k.prefix}...</code>,
            <div key="s" className="flex gap-1">{k.scopes.map((s: string) => <Badge key={s}>{s}</Badge>)}</div>, fmtDate(k.created), fmtDate(k.last_used),
            <Button key="r" small variant="danger" onClick={() => window.confirm(`Revoke ${k.name}? Anything using it stops working immediately.`) && guard(() => api(`/apikeys/${k.id}`, { method: "DELETE" }))}><Trash2 className="w-3.5 h-3.5" />Revoke</Button>])}
            empty={<Empty title="No API keys">Create a key above to use the HTTP API.</Empty>} />
        )}
      </Card>
      <Card title="Using the API">
        <div className="space-y-4">{snippets.map(([label, cmd]) => (
          <div key={label}><div className="text-xs text-neutral-400 mb-1.5">{label}</div><pre tabIndex={0} className="text-xs bg-neutral-950 border border-neutral-800 rounded-lg p-3 overflow-x-auto text-neutral-300">{cmd}</pre></div>))}</div>
        <p className="text-[11px] text-neutral-500 mt-4">Web pages and PDFs can also be imported by URL from the Knowledge base page. Websites, databases, cloud drives and wikis are kept in sync from the Connectors page.</p>
      </Card>
      {user.role === "admin" && <Webhooks />}
    </Page>
  );
}
