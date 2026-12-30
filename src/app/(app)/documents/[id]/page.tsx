"use client";
import { ChevronLeft, ChevronRight, Download } from "lucide-react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { Suspense, useRef, useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Progress, Select, Spinner, statusTone, Table, Toggle } from "@/components/ui";
import { api, atSeconds, fmtBytes, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";
import { visibility } from "../../knowledge/page";

function Inspector() {
  const { id } = useParams<{ id: string }>();
  const { can, user } = useApp();
  const params = useSearchParams();
  const [page, setPage] = useState(Number(params.get("page")) || 1);
  const player = useRef<HTMLVideoElement>(null);
  const seek = (t: number) => { const p = player.current; if (p) { p.currentTime = t; p.play().catch(() => {}); } };
  const [offset, setOffset] = useState(0);
  const { data: d, error, loading, reload } = useLoad<J>(`/documents/${id}`, 1500, (x) => ["queued", "running"].includes(x.job?.status));
  const paged = !!d && d.pages > 0;
  const visual = !!d && (d.ext === "pdf" || ["png", "jpg", "jpeg", "webp"].includes(d.ext));
  const chunks = useLoad<J>(d?.status === "ready" ? `/documents/${id}/chunks?${paged ? `page=${page}` : `offset=${offset}&limit=20`}` : null);
  const [re, setRe] = useState<J | null>(null);
  const [diff, setDiff] = useState<J | null>(null);  // what this version says differently from the one before
  const [acl, setAcl] = useState({ visibility: "org", department: user.department });
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  if (loading) return <Spinner />;
  if (error || !d) return <Page title="Document"><ErrorNote error={error || "Not found"} /><Link href="/knowledge" className="text-sm text-indigo-400">Back to knowledge base</Link></Page>;
  const c = d.meta.chunking || {};
  const form = re || { chunk_strategy: c.chunk_strategy || "auto", chunk_size: c.chunk_size || 800, chunk_overlap: c.chunk_overlap ?? 120, parent_child: c.parent_child ?? true };
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(""); setMsg("");
    try { await fn(); setMsg(ok); reload(); chunks.reload(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <Page title={d.filename} sub={`Version ${d.version} · ${fmtBytes(d.size)} · uploaded ${fmtDate(d.created)}`}
      action={<a href={`/api/v1/documents/${d.id}/file`}><Button variant="ghost"><Download className="w-4 h-4" />Original</Button></a>}>
      <div className="flex flex-wrap gap-2">
        <Badge tone={statusTone(d.status)}>{d.status}</Badge>
        <Badge>parser: {d.meta.parser || "-"}</Badge>{d.pages > 0 && <Badge>{d.pages} pages</Badge>}<Badge>{d.n_chunks} chunks · {d.indexed_vectors} vectors</Badge>
        <Badge>access: {visibility(d.acl)}</Badge>
        {Object.entries(d.meta.kinds || {}).map(([k, v]) => <Badge key={k} tone="indigo">{String(v)} {k}</Badge>)}
        {d.meta.graph && <Badge tone="indigo">{d.meta.graph.triples} graph facts</Badge>}
        {d.meta.suspicious_chunks > 0 && <Badge tone="amber">{d.meta.suspicious_chunks} chunk(s) quarantined as possible prompt injection</Badge>}
      </div>
      {d.error && <ErrorNote error={`Extraction failed: ${d.error}`} />}
      {d.job && ["queued", "running"].includes(d.job.status) && <Card><div className="text-xs text-neutral-400 mb-2">{d.job.kind}: {d.job.stage}</div><Progress value={d.job.progress} /></Card>}
      {(d.meta.warnings || []).length > 0 && <Card title="Extraction notes"><ul className="text-xs text-amber-300/90 list-disc pl-4 space-y-1">{d.meta.warnings.map((w: string) => <li key={w}>{w}</li>)}</ul></Card>}

      {d.meta.duration_s !== undefined && d.status === "ready" && (
        <Card title={`Recording, ${Math.floor(d.meta.duration_s / 60)} min ${d.meta.duration_s % 60} s${d.meta.language ? `, language ${d.meta.language}` : ""}${d.meta.speakers > 1 ? `, ${d.meta.speakers} speakers` : ""}${d.meta.frames ? `, ${d.meta.frames} pictures read` : ""}`}>
          {/* a video element plays sound-only files too; the transcript below is its text alternative */}
          <video ref={player} controls preload="metadata" src={`/api/v1/documents/${id}/media`} aria-label={`Recording ${d.filename}`}
            className={["mp4", "webm", "mov", "mkv"].includes(d.ext) ? "w-full max-h-[50vh] rounded bg-black" : "w-full h-12"}
            onLoadedMetadata={(e) => { const t = Number(params.get("t")); if (t > 0) e.currentTarget.currentTime = t; }} />
          <p className="text-[11px] text-neutral-500 mt-2">Each passage of the transcript below starts at the time on its label. Select a time to play from there.</p>
        </Card>
      )}
      <div className="grid lg:grid-cols-2 gap-4">
        {visual && (
          <Card title="Page preview" action={paged && (
            <div className="flex items-center gap-2 text-xs text-neutral-400">
              <Button small variant="ghost" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft className="w-3.5 h-3.5" /></Button>
              Page {page} / {d.pages}
              <Button small variant="ghost" aria-label="Next page" disabled={page >= d.pages} onClick={() => setPage(page + 1)}><ChevronRight className="w-3.5 h-3.5" /></Button>
            </div>)}>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img key={page} src={`/api/v1/documents/${d.id}/pages/${paged ? page : 1}`} alt={`Page ${page}`} className="w-full rounded border border-neutral-800 bg-white" />
          </Card>
        )}
        <Card className={visual ? "" : "lg:col-span-2"} title={paged ? `Extracted chunks on ${d.ext === "pptx" ? "slide" : d.ext === "xlsx" ? "sheet" : "page"} ${page}` : "Extracted chunks"}
          action={!visual && paged ? (
            <div className="flex items-center gap-2 text-xs text-neutral-400">
              <Button small variant="ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft className="w-3.5 h-3.5" /></Button>{page} / {d.pages}
              <Button small variant="ghost" disabled={page >= d.pages} onClick={() => setPage(page + 1)}><ChevronRight className="w-3.5 h-3.5" /></Button>
            </div>) : !paged && chunks.data && chunks.data.total > 20 ? (
            <div className="flex items-center gap-2 text-xs text-neutral-400">
              <Button small variant="ghost" disabled={!offset} onClick={() => setOffset(offset - 20)}><ChevronLeft className="w-3.5 h-3.5" /></Button>{offset + 1}-{Math.min(offset + 20, chunks.data.total)} of {chunks.data.total}
              <Button small variant="ghost" disabled={offset + 20 >= chunks.data.total} onClick={() => setOffset(offset + 20)}><ChevronRight className="w-3.5 h-3.5" /></Button>
            </div>) : null}>
          {chunks.loading ? <Spinner /> : !chunks.data?.chunks.length ? <Empty title={d.status === "ready" ? "No text was extracted here" : "Not indexed yet"} /> : (
            <div className="space-y-3 max-h-[70vh] overflow-y-auto custom-scrollbar pr-1">
              {chunks.data.chunks.map((ch: J) => (
                <div key={ch.id} className="border border-neutral-800 rounded-lg p-3 bg-neutral-950/50">
                  <div className="flex flex-wrap gap-1.5 mb-2"><Badge>#{ch.idx}</Badge><Badge tone="indigo">{ch.kind}</Badge>{ch.section && (atSeconds(ch.section) === null ? <Badge>{ch.section}</Badge>
                    : <button className="text-[11px] px-1.5 py-0.5 rounded bg-neutral-800 text-indigo-300 hover:underline" onClick={() => seek(atSeconds(ch.section)!)} aria-label={`Play from ${ch.section.slice(3)}`}>{ch.section}</button>)}
                    {ch.parent_id && <Badge>has parent</Badge>}{ch.suspicious && <Badge tone="amber">quarantined</Badge>}</div>
                  <pre tabIndex={0} className="whitespace-pre-wrap text-xs text-neutral-300 font-sans overflow-x-auto">{ch.text}</pre>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      {(d.meta.tables || []).length > 0 && (
        <Card title="Structured tables (queryable by the agent's read-only SQL tool)">
          <Table head={["Table", "Rows", "Columns"]} rows={d.meta.tables.map((t: J) => [<code key="t">{t.name}</code>, t.rows, t.columns.join(", ")])} />
        </Card>
      )}

      <div className="grid lg:grid-cols-2 gap-4">
        <Card title="Versions">
          <Table head={["Version", "Status", "Size", "Uploaded"]} rows={d.versions.map((v: J) => [v.id === d.id ? `v${v.version} (this)` : <Link key="v" className="text-indigo-300 hover:underline" href={`/documents/${v.id}`}>v{v.version}</Link>,
            <Badge key="s" tone={statusTone(v.status)}>{v.status}</Badge>, fmtBytes(v.size), fmtDate(v.created)])} />
          {d.version > 1 && d.status !== "failed" && !diff && <div className="mt-3"><Button small variant="ghost" onClick={() => api<J>(`/documents/${id}/changes`).then(setDiff).catch((e) => setErr(e.message))}>What changed since v{d.version - 1}</Button></div>}
          {diff && (
            <div className="mt-3 text-xs space-y-2" role="status">
              <p className="text-neutral-400">v{diff.from.version} to v{diff.to.version}: {diff.counts.changed} sentences changed, {diff.counts.added} added, {diff.counts.removed} removed, {diff.unchanged} unchanged.</p>
              {diff.changed.slice(0, 40).map((c: J, i: number) => <div key={`c${i}`} className="border-l-2 border-amber-500/60 pl-2"><div className="text-neutral-500 line-through">{c.before}</div><div className="text-neutral-200">{c.after}</div>
                {c.values_after.length > 0 && <div className="text-amber-300">{c.values_before.join(", ") || "(none)"} became {c.values_after.join(", ")}</div>}</div>)}
              {diff.added.slice(0, 40).map((s: string, i: number) => <div key={`a${i}`} className="border-l-2 border-emerald-500/60 pl-2 text-neutral-200">Added: {s}</div>)}
              {diff.removed.slice(0, 40).map((s: string, i: number) => <div key={`r${i}`} className="border-l-2 border-red-500/60 pl-2 text-neutral-500">Removed: {s}</div>)}
            </div>
          )}
        </Card>
        {can("write") && d.status !== "superseded" && (
          <Card title="Re-index and permissions">
            <div className="grid grid-cols-3 gap-3">
              <Field label="Strategy"><Select value={form.chunk_strategy} onChange={(e) => setRe({ ...form, chunk_strategy: e.target.value })}>{["auto", "recursive", "semantic", "section", "page", "fixed"].map((s) => <option key={s}>{s}</option>)}</Select></Field>
              <Field label="Chunk size (chars)"><Input type="number" min={100} max={8000} value={form.chunk_size} onChange={(e) => setRe({ ...form, chunk_size: Number(e.target.value) })} /></Field>
              <Field label="Overlap"><Input type="number" min={0} value={form.chunk_overlap} onChange={(e) => setRe({ ...form, chunk_overlap: Number(e.target.value) })} /></Field>
            </div>
            <div className="flex items-center justify-between mt-3">
              <Toggle label="Parent-child chunks" checked={form.parent_child} onChange={(v) => setRe({ ...form, parent_child: v })} />
              <Button small onClick={() => run(() => api(`/documents/${d.id}/reindex`, { body: form }), "Re-indexing started")}>Re-index</Button>
            </div>
            <div className="grid grid-cols-3 gap-3 mt-5 items-end border-t border-neutral-800 pt-4">
              <Field label="Who can read it"><Select value={acl.visibility} onChange={(e) => setAcl({ ...acl, visibility: e.target.value })}><option value="org">Everyone</option><option value="department">Department</option><option value="group">Group</option><option value="private">Only me</option></Select></Field>
              <Field label="Department or group"><Input disabled={acl.visibility !== "department" && acl.visibility !== "group"} value={acl.department} onChange={(e) => setAcl({ ...acl, department: e.target.value })} /></Field>
              <Button small variant="ghost" onClick={() => run(() => api(`/documents/${d.id}`, { method: "PATCH", body: acl }), "Permissions updated")}>Apply</Button>
            </div>
            {msg && <div className="text-xs text-emerald-400 mt-3">{msg}</div>}
            <div className="mt-3"><ErrorNote error={err} /></div>
          </Card>
        )}
      </div>
    </Page>
  );
}

export default function DocumentPage() {
  return <Suspense fallback={<Spinner />}><Inspector /></Suspense>;
}
