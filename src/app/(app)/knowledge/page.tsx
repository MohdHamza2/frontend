"use client";
import { Globe, Network, RefreshCw, Trash2, Upload } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Progress, Select, Spinner, statusTone, Table } from "@/components/ui";
import { api, fmtBytes, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const busyDoc = (d: J) => ["queued", "processing"].includes(d.status) || ["queued", "running"].includes(d.job?.status);
export const visibility = (acl: string[]) => (acl.includes("org") ? "Everyone" : acl.find((a) => a.startsWith("dept:"))?.replace("dept:", "Dept: ") || acl.find((a) => a.startsWith("group:"))?.replace("group:", "Group: ") || "Private");

export default function Knowledge() {
  const { ws, can, user } = useApp();
  const [find, setFind] = useState("");
  const [shown, setShown] = useState(200);  // a workspace can hold thousands of documents: page them instead of rendering every row
  const { data: docs, error, loading, reload } = useLoad<J[]>(`/documents?workspace_id=${ws.id}&limit=${shown}&q=${encodeURIComponent(find)}`, 1500, (d) => d.some(busyDoc));
  const fileRef = useRef<HTMLInputElement>(null);
  const [opts, setOpts] = useState({ visibility: "org", department: user.department, chunk_strategy: "" });
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState<{ ok: boolean; msg: string }[]>([]);
  const write = can("write");

  const upload = async (files: FileList | null) => {
    if (!files?.length) return;
    setBusy(true);
    const out: { ok: boolean; msg: string }[] = [];
    for (const file of Array.from(files)) {
      const form = new FormData();
      form.append("file", file);
      form.append("workspace_id", String(ws.id));
      form.append("visibility", opts.visibility);
      form.append("department", opts.department);
      if (opts.chunk_strategy) form.append("chunk_strategy", opts.chunk_strategy);
      try {
        out.push({ ok: true, msg: (await api("/documents/upload-doc", { form })).message });
      } catch (e) {
        out.push({ ok: false, msg: `${file.name}: ${(e as Error).message}` });
      }
      setNotes([...out]);
    }
    if (fileRef.current) fileRef.current.value = "";
    setBusy(false);
    reload();
  };
  const act = async (fn: () => Promise<J>, okMsg: string) => {
    try {
      const r = await fn();
      setNotes([{ ok: true, msg: r.message || okMsg }]);
    } catch (e) {
      setNotes([{ ok: false, msg: (e as Error).message }]);
    }
    reload();
  };

  return (
    <Page title="Knowledge base" sub="Upload, version, re-index and delete the documents this workspace can answer from.">
      {write ? (
        <Card title="Add documents">
          <div className="grid md:grid-cols-4 gap-4 items-end">
            <Field label="Who can read it"><Select value={opts.visibility} onChange={(e) => setOpts({ ...opts, visibility: e.target.value })}>
              <option value="org">Everyone in the organization</option><option value="department">One department</option><option value="group">One group</option><option value="private">Only me</option></Select></Field>
            <Field label="Department or group"><Input value={opts.department} disabled={opts.visibility !== "department" && opts.visibility !== "group"} onChange={(e) => setOpts({ ...opts, department: e.target.value })} /></Field>
            <Field label="Chunking"><Select value={opts.chunk_strategy} onChange={(e) => setOpts({ ...opts, chunk_strategy: e.target.value })}>
              <option value="">Workspace default ({ws.settings.chunk_strategy})</option>
              {["auto", "recursive", "semantic", "section", "page", "fixed"].map((s) => <option key={s}>{s}</option>)}</Select></Field>
            <div>
              <input ref={fileRef} type="file" multiple className="hidden" onChange={(e) => upload(e.target.files)}
                accept=".pdf,.docx,.pptx,.xlsx,.csv,.html,.htm,.txt,.md,.png,.jpg,.jpeg,.webp,.py,.js,.ts,.json,.sql,.yaml,.yml" />
              <Button busy={busy} onClick={() => fileRef.current?.click()} className="w-full"><Upload className="w-4 h-4" />Upload files</Button>
            </div>
          </div>
          <form className="flex gap-2 mt-4" onSubmit={(e) => { e.preventDefault(); act(() => api("/documents/import-url", { body: { url, workspace_id: ws.id, visibility: opts.visibility, department: opts.department } }), "Importing"); setUrl(""); }}>
            <Input type="url" required placeholder="Or import a public web page or PDF by URL: https://..." value={url} onChange={(e) => setUrl(e.target.value)} />
            <Button variant="ghost" type="submit"><Globe className="w-4 h-4" />Import</Button>
          </form>
          <p className="text-[11px] text-neutral-500 mt-3">PDF (scanned pages are OCR&apos;d), DOCX, PPTX, XLSX, CSV, HTML, Markdown, text, source code and images. Uploading a changed file under the same name creates a new version.</p>
          <div className="mt-3 space-y-1.5">{notes.map((n, i) => n.ok ? <div key={i} className="text-xs text-emerald-400">{n.msg}</div> : <ErrorNote key={i} error={n.msg} />)}</div>
        </Card>
      ) : <div className="text-xs text-neutral-500">Your role is read-only: ask an editor or admin to add documents.</div>}

      <Card title={`Documents${docs ? ` (${docs.length === shown ? `first ${shown}` : docs.length})` : ""}`} action={
        <div className="flex items-center gap-2">
          <Input aria-label="Find a document by name" placeholder="Find by name..." className="w-48" value={find} onChange={(e) => { setFind(e.target.value); setShown(200); }} />
          <Button small variant="ghost" onClick={reload}><RefreshCw className="w-3.5 h-3.5" />Refresh</Button>
        </div>}>
        <ErrorNote error={error} retry={reload} />
        {loading ? <Spinner /> : (
          <Table head={["Name", "Status", "Pages", "Chunks", "Size", "Access", "Uploaded", ""]}
            rows={(docs || []).map((d) => [
              <div key="n" className="min-w-48">
                <Link href={`/documents/${d.id}`} className="text-indigo-300 hover:underline">{d.filename}</Link>
                {d.version > 1 && <span className="ml-2 text-[11px] text-neutral-500">v{d.version}</span>}
                {d.meta.suspicious_chunks > 0 && <span className="ml-2"><Badge tone="amber">{d.meta.suspicious_chunks} quarantined</Badge></span>}
                {d.error && <div className="text-[11px] text-red-400 mt-0.5">{d.error}</div>}
              </div>,
              <div key="s" className="w-36">
                <Badge tone={statusTone(busyDoc(d) && d.status === "ready" ? "running" : d.status)}>{busyDoc(d) && d.status === "ready" ? d.job.kind : d.status}</Badge>
                {busyDoc(d) && d.job && <div className="mt-1.5"><Progress value={d.job.progress} /><div className="text-[10px] text-neutral-500 mt-1">{d.job.stage}</div></div>}
              </div>,
              d.pages || "-", d.n_chunks, fmtBytes(d.size), visibility(d.acl), fmtDate(d.created),
              write && (
                <div key="a" className="flex gap-1 justify-end">
                  <Button small variant="ghost" title="Re-index with current settings" disabled={busyDoc(d)} onClick={() => act(() => api(`/documents/${d.id}/reindex`, { body: {} }), "Re-indexing started")}><RefreshCw className="w-3.5 h-3.5" /></Button>
                  <Button small variant="ghost" title="Extract knowledge graph (one LLM call per chunk)" disabled={busyDoc(d) || d.status !== "ready"} onClick={() => act(() => api(`/documents/${d.id}/graph`, { method: "POST" }), "Graph extraction started")}><Network className="w-3.5 h-3.5" /></Button>
                  <Button small variant="danger" title="Delete all versions" onClick={() => window.confirm(`Permanently delete ${d.filename} and everything indexed from it?`) && act(() => api(`/documents/${d.id}`, { method: "DELETE" }), "Deleted")}><Trash2 className="w-3.5 h-3.5" /></Button>
                </div>
              ),
            ])}
            empty={find ? <Empty title="No document name matches" /> : <Empty title="This workspace has no documents">Upload a file above. It is parsed, chunked, embedded and indexed in the background, and progress shows here.</Empty>} />
        )}
        {docs?.length === shown && <div className="mt-3"><Button small variant="ghost" onClick={() => setShown(shown + 200)}>Show more</Button></div>}
      </Card>
    </Page>
  );
}
