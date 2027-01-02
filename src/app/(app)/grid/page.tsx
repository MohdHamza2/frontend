"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Progress, Spinner, statusTone, Textarea } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const MAX_DOCS = 25, MAX_QUESTIONS = 8;
const TONE: Record<string, string> = { supported: "green", contradicted: "red", unverified: "amber" };

export default function Grid() {
  const { ws } = useApp();
  const list = useLoad<J[]>(`/grids?workspace_id=${ws.id}`, 3000, (d) => d.some((g) => g.status === "running"));
  const docs = useLoad<J[]>(`/documents?workspace_id=${ws.id}`);
  const [open, setOpen] = useState<number | null>(null);
  const grid = useLoad<J>(open ? `/grids/${open}` : null, 2000, (d) => d.status === "running");
  const [name, setName] = useState("");
  const [picked, setPicked] = useState<number[]>([]);
  const [questions, setQuestions] = useState("");
  const [filter, setFilter] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const ready = (docs.data || []).filter((d) => d.status === "ready");
  const shown = ready.filter((d) => d.filename.toLowerCase().includes(filter.toLowerCase()));
  const columns = questions.split("\n").map((q) => q.trim()).filter(Boolean);
  const toggle = (id: number) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  const create = () => {
    setErr(""); setBusy(true);
    api<J>("/grids", { body: { name, workspace_id: ws.id, doc_ids: picked, columns } })
      .then((g) => { setOpen(g.id); setName(""); setPicked([]); setQuestions(""); return list.reload(); })
      .catch((e) => setErr(e.message)).finally(() => setBusy(false));
  };
  const remove = (id: number) => api(`/grids/${id}`, { method: "DELETE" }).then(() => { if (open === id) setOpen(null); return list.reload(); }).catch((e) => setErr(e.message));
  const g = open && grid.data?.id === open ? grid.data : null;
  return (
    <Page title="Document grid" sub="Ask the same questions of many documents at once. Each cell is answered from its own document only, with the page it was taken from and whether the check found that page to support it. A blank cell means the document does not say.">
      <ErrorNote error={err || list.error || docs.error} />
      <Card title="New grid">
        <div className="grid md:grid-cols-2 gap-4">
          <div>
            <Field label={`Documents (${picked.length} of up to ${MAX_DOCS})`}>
              <Input placeholder="Filter by name" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter documents by name" />
            </Field>
            <div className="mt-2 max-h-56 overflow-y-auto rounded-lg border border-neutral-800 divide-y divide-neutral-800" role="group" aria-label="Documents to ask">
              {docs.loading ? <Spinner /> : shown.length === 0 ? <div className="p-3 text-xs text-neutral-500">No indexed document matches.</div> : shown.map((d) => (
                <label key={d.id} className="flex items-center gap-2 px-3 py-1.5 text-xs text-neutral-300 hover:bg-neutral-800/50">
                  <input type="checkbox" checked={picked.includes(d.id)} disabled={!picked.includes(d.id) && picked.length >= MAX_DOCS} onChange={() => toggle(d.id)} />
                  <span className="truncate">{d.filename}</span>
                </label>))}
            </div>
          </div>
          <div className="space-y-3">
            <Field label="Name (optional)"><Input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} /></Field>
            <Field label={`Questions, one per line (${columns.length} of up to ${MAX_QUESTIONS})`} hint="For example: What is the payment term? Who may terminate, and with what notice?">
              <Textarea rows={5} value={questions} onChange={(e) => setQuestions(e.target.value)} />
            </Field>
            <div className="flex items-center gap-3">
              <Button onClick={create} busy={busy} disabled={!picked.length || !columns.length || columns.length > MAX_QUESTIONS}>Fill in {picked.length * columns.length || ""} cells</Button>
              <span className="text-[11px] text-neutral-500">Each cell is one question to the language model and counts towards the daily limit.</span>
            </div>
          </div>
        </div>
      </Card>

      <Card title="Your grids">
        {list.loading ? <Spinner /> : !list.data?.length ? <Empty title="No grid yet">Pick documents and questions above. A grid is private to you.</Empty> : (
          <ul className="divide-y divide-neutral-800">
            {list.data.map((x) => (
              <li key={x.id} className="flex items-center gap-3 py-2 text-sm">
                <button className="text-indigo-300 hover:underline text-left truncate" aria-current={open === x.id} onClick={() => setOpen(x.id)}>{x.name}</button>
                <Badge tone={statusTone(x.status)}>{x.status === "running" ? `${x.done} of ${x.total}` : x.status}</Badge>
                <span className="text-xs text-neutral-500 ml-auto shrink-0">{x.documents} documents, {x.columns.length} questions, {fmtDate(x.created)}</span>
                <Button small variant="ghost" onClick={() => remove(x.id)} aria-label={`Delete grid ${x.name}`}>Delete</Button>
              </li>))}
          </ul>)}
      </Card>

      {open && (
        <Card title={g?.name || "Grid"} action={g && <a className="text-xs text-indigo-300 hover:underline" href={`/api/v1/grids/${g.id}/export`} download>Download as CSV</a>}>
          {!g ? (grid.error ? <ErrorNote error={grid.error} /> : <Spinner />) : (
            <>
              {g.status === "running" && <div className="mb-3" role="status"><Progress value={g.total ? g.done / g.total : 0} label={`${g.done} of ${g.total} cells filled`} /></div>}
              {g.status === "failed" && <ErrorNote error={g.error} />}
              {g.rows.length === 0 ? <Empty title="No document of this grid is open to you any more" /> : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs border-separate border-spacing-0">
                    <thead><tr>
                      <th scope="col" className="text-left text-neutral-400 font-medium p-2 border-b border-neutral-800 sticky left-0 bg-neutral-900">Document</th>
                      {g.columns.map((q: string) => <th key={q} scope="col" className="text-left text-neutral-400 font-medium p-2 border-b border-neutral-800 min-w-56">{q}</th>)}
                    </tr></thead>
                    <tbody>
                      {g.rows.map((r: J) => (
                        <tr key={r.doc_id} className="align-top">
                          <th scope="row" className="text-left font-normal p-2 border-b border-neutral-800 sticky left-0 bg-neutral-900 max-w-48">
                            <Link className="text-indigo-300 hover:underline break-words" href={`/documents/${r.doc_id}`}>{r.filename}</Link>
                            {!r.current && <div className="text-[11px] text-amber-400">an earlier version</div>}
                          </th>
                          {g.columns.map((q: string, i: number) => {
                            const c = r.cells[i];
                            return (
                              <td key={q} className="p-2 border-b border-neutral-800">
                                {!c ? <span className="text-neutral-600">{g.status === "running" ? "Waiting..." : "Not filled"}</span> : c.abstained ? <span className="text-neutral-500">Not stated</span> : (
                                  <>
                                    <div className="text-neutral-200 whitespace-pre-wrap">{c.answer}</div>
                                    <div className="mt-1 flex items-center gap-2">
                                      <Badge tone={TONE[c.verdict] || "gray"}>{c.verdict}</Badge>
                                      {c.quote && <Link className="text-indigo-300 hover:underline" href={`/documents/${r.doc_id}${c.page ? `?page=${c.page}` : ""}`} title={c.quote}>{c.page ? `page ${c.page}` : "source"}</Link>}
                                    </div>
                                  </>)}
                              </td>);
                          })}
                        </tr>))}
                    </tbody>
                  </table>
                </div>)}
            </>)}
        </Card>)}
    </Page>
  );
}
