"use client";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, ErrorNote, Field, Input, Page, Select, Spinner, Table, Toggle } from "@/components/ui";
import { api, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const FLAGS: [string, string, string][] = [
  ["rerank", "Cross-encoder reranking", "Re-scores candidates; also gates abstention. Adds about a second on CPU."],
  ["rewrite", "Query rewriting", "Makes follow-up questions standalone using chat history (one LLM call)."],
  ["expand", "Query expansion", "Adds paraphrases to widen recall (one LLM call)."],
  ["hyde", "HyDE", "Searches with a hypothetical answer (one LLM call)."],
  ["decompose", "Decompose multi-part questions", "Splits a question into sub-questions and retrieves for each."],
  ["dynamic_k", "Dynamic top-K", "Drops results far below the best score instead of always sending K."],
  ["parent_child", "Parent-child chunks", "Match on small chunks, send the larger parent section to the model."],
  ["graph", "Knowledge-graph retrieval", "Adds chunks linked to entities in the question (needs a built graph)."],
  ["graph_two_hop", "Graph: follow a second step", "Also follows the entities the first step leads to, for questions that join two documents (the lead of a project, then where that person works)."],
  ["graph_resolve", "Graph: match name variants", "Treats a title, an initial, a surname alone or an acronym as the full name it points to, when only one full name fits."],
  ["exclude_suspicious", "Quarantine suspicious chunks", "Keeps chunks that look like prompt injection out of the context."],
];

function Password() {
  const [f, setF] = useState({ current_password: "", new_password: "" });
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setNote(null);
    try {
      await api("/auth/password", { body: f });
      setF({ current_password: "", new_password: "" });
      setNote({ ok: true, text: "Password changed. Your other sessions were signed out and your API keys were revoked." });
    } catch (e) { setNote({ ok: false, text: (e as Error).message }); }
  };
  return (
    <Card title="Your password">
      <form className="grid md:grid-cols-3 gap-4 items-end" onSubmit={submit}>
        <Field label="Current password"><Input required type="password" autoComplete="current-password" value={f.current_password} onChange={(e) => setF({ ...f, current_password: e.target.value })} /></Field>
        <Field label="New password" hint="At least 8 characters."><Input required type="password" minLength={8} autoComplete="new-password" value={f.new_password} onChange={(e) => setF({ ...f, new_password: e.target.value })} /></Field>
        <div><Button type="submit">Change password</Button></div>
      </form>
      {note && (note.ok ? <div className="text-xs text-emerald-400 mt-3" role="status">{note.text}</div> : <div className="mt-3"><ErrorNote error={note.text} /></div>)}
    </Card>
  );
}

function Settings() {
  const { ws, workspaces, setWs, reloadWorkspaces, can } = useApp();
  const models = useLoad<J>("/settings/models");
  const [cfg, setCfg] = useState<J>(ws.settings);
  const [name, setName] = useState(ws.name);
  const [newWs, setNewWs] = useState("");
  const [members, setMembers] = useState<string>((ws.members ?? []).join(", "));
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const admin = can("admin");
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(""); setMsg("");
    try { await fn(); await reloadWorkspaces(); setMsg(ok); } catch (e) { setErr((e as Error).message); }
  };
  const numField = (k: string, label: string, p: J) => (
    <Field label={label}><Input type="number" disabled={!admin} value={cfg[k]} {...p} onChange={(e) => setCfg({ ...cfg, [k]: Number(e.target.value) })} /></Field>
  );
  const m = models.data;
  return (
    <Page title="Models and retrieval" sub="Model endpoints are set by the server environment; retrieval behaviour is configured per workspace.">
      <Card title="Models and infrastructure">
        <ErrorNote error={models.error} retry={models.reload} />
        {models.loading || !m ? <Spinner /> : (
          <Table head={["Component", "In use", "Status"]} rows={[
            ["Answer model (LLM)", `${m.llm.model} at ${m.llm.endpoint}`, <Badge key="s" tone={m.llm.ok ? "green" : "red"}>{m.llm.ok ? "reachable" : m.llm.error || "unreachable"}</Badge>],
            ["Dense embeddings", m.embedding, <Badge key="s" tone="green">local</Badge>],
            ["Sparse retrieval", m.sparse, <Badge key="s" tone="green">local</Badge>],
            ["Reranker", m.reranker, <Badge key="s" tone="green">local</Badge>],
            ["Vision model (image captions)", m.vision || "not configured", <Badge key="s" tone={m.vision ? "green" : "gray"}>{m.vision ? "enabled" : "OCR only"}</Badge>],
            ["Vector store", m.vector_store, ""], ["Database", m.database, ""],
            ["File encryption at rest", m.encryption_at_rest ? "Fernet (AES)" : "off", <Badge key="s" tone={m.encryption_at_rest ? "green" : "amber"}>{m.encryption_at_rest ? "on" : "set STORAGE_ENCRYPTION_KEY"}</Badge>],
          ]} />
        )}
      </Card>

      <Card title={`Retrieval settings for "${ws.name}"`}>
        {!admin && <p className="text-xs text-neutral-500 mb-4">Only admins can change these.</p>}
        <div className="grid md:grid-cols-4 gap-4">
          <Field label="Search mode"><Select disabled={!admin} value={cfg.mode} onChange={(e) => setCfg({ ...cfg, mode: e.target.value })}><option value="hybrid">Hybrid (dense + BM25, RRF)</option><option value="dense">Dense only</option><option value="sparse">Sparse only</option></Select></Field>
          {numField("top_k", "Top K", { min: 1, max: 20 })}
          {numField("candidate_k", "Candidates per search", { min: 5, max: 100 })}
          {numField("min_score", "Min rerank score", { min: 0, max: 1, step: 0.001 })}
          {numField("min_confidence", "Reliability cut (0 = off)", { min: 0, max: 1, step: 0.01 })}
          <Field label="Chunking strategy"><Select disabled={!admin} value={cfg.chunk_strategy} onChange={(e) => setCfg({ ...cfg, chunk_strategy: e.target.value })}>{["auto", "recursive", "semantic", "section", "page", "fixed"].map((s) => <option key={s}>{s}</option>)}</Select></Field>
          {numField("chunk_size", "Chunk size (chars)", { min: 100, max: 8000 })}
          {numField("chunk_overlap", "Chunk overlap", { min: 0, max: 2000 })}
          <Field label="Answer model override" hint="Model name on the configured endpoint; blank uses the default."><Input disabled={!admin} placeholder={m?.llm.model} value={cfg.llm_model} onChange={(e) => setCfg({ ...cfg, llm_model: e.target.value })} /></Field>
        </div>
        <div className="grid md:grid-cols-3 gap-3 mt-5">
          {FLAGS.map(([k, label, hint]) => <Toggle key={k} label={label} hint={hint} disabled={!admin} checked={!!cfg[k]} onChange={(v) => setCfg({ ...cfg, [k]: v })} />)}
        </div>
        <p className="text-[11px] text-neutral-500 mt-4">Chunking changes apply to new uploads and re-indexed documents. Everything else takes effect on the next query.</p>
        {admin && <div className="flex items-center gap-3 mt-4"><Button onClick={() => run(() => api(`/workspaces/${ws.id}`, { method: "PATCH", body: { settings: cfg } }), "Retrieval settings saved")}>Save settings</Button>
          {msg && <span className="text-xs text-emerald-400">{msg}</span>}</div>}
        <div className="mt-3"><ErrorNote error={err} /></div>
      </Card>

      <Card title="Workspaces">
        <Table head={["Name", "Documents", "Who can open it", ""]} rows={workspaces.map((w) => [
          <button key="n" className={w.id === ws.id ? "text-indigo-300" : "hover:text-indigo-300"} onClick={() => setWs(w.id)}>{w.name}{w.id === ws.id ? " (current)" : ""}</button>, w.documents,
          w.restricted ? (w.members ?? []).join(", ") || "Restricted" : "Everyone in the organization",
          admin && workspaces.length > 1 && <Button key="d" small variant="danger" aria-label={`Delete ${w.name}`}
            onClick={() => window.confirm(`Delete workspace ${w.name} and permanently delete its ${w.documents} document(s)?`) && run(() => api(`/workspaces/${w.id}`, { method: "DELETE" }), "Workspace deleted")}><Trash2 className="w-3.5 h-3.5" /></Button>])} />
        {admin && (
          <div className="grid md:grid-cols-2 gap-4 mt-4 pt-4 border-t border-neutral-800">
            <form className="flex gap-2 items-end" onSubmit={(e) => { e.preventDefault(); run(() => api(`/workspaces/${ws.id}`, { method: "PATCH", body: { name } }), "Workspace renamed"); }}>
              <div className="flex-1"><Field label="Rename current workspace"><Input required value={name} onChange={(e) => setName(e.target.value)} /></Field></div><Button variant="ghost" type="submit">Rename</Button>
            </form>
            <form className="flex gap-2 items-end" onSubmit={(e) => { e.preventDefault(); run(() => api("/workspaces", { body: { name: newWs } }), "Workspace created"); setNewWs(""); }}>
              <div className="flex-1"><Field label="New workspace"><Input required placeholder="e.g. Legal" value={newWs} onChange={(e) => setNewWs(e.target.value)} /></Field></div><Button type="submit"><Plus className="w-4 h-4" />Create</Button>
            </form>
            <form className="flex gap-2 items-end md:col-span-2" onSubmit={(e) => { e.preventDefault(); run(() => api(`/workspaces/${ws.id}`, { method: "PATCH", body: { members: members.split(",").map((m) => m.trim()).filter(Boolean) } }), "Access updated"); }}>
              <div className="flex-1"><Field label="Who can open the current workspace" hint="Comma-separated: dept:finance, group:legal, user:ana@example.com. Empty = everyone in the organization. Admins can always open it.">
                <Input placeholder="Everyone in the organization" value={members} onChange={(e) => setMembers(e.target.value)} /></Field></div><Button variant="ghost" type="submit">Save access</Button>
            </form>
          </div>
        )}
      </Card>
      <Password />
    </Page>
  );
}

// Keyed by workspace so the form resets when the workspace is switched.
export default function SettingsPage() {
  const { ws } = useApp();
  return <Settings key={ws.id} />;
}
