"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Spinner } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const EVERY: [number, string][] = [[1, "Every hour"], [6, "Every 6 hours"], [24, "Every day"], [168, "Every week"]];
const where = (s: J) => <Link key={`${s.doc_id}-${s.page}`} className="text-indigo-300 hover:underline" href={`/documents/${s.doc_id}${s.page ? `?page=${s.page}` : ""}`}>{s.filename}{s.page ? `, page ${s.page}` : ""}</Link>;

export default function Watches() {
  const { ws } = useApp();
  const list = useLoad<J[]>(`/watches?workspace_id=${ws.id}`, 3000, (d) => d.some((w) => w.pending));
  const [question, setQuestion] = useState("");
  const [every, setEvery] = useState(24);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState<number | "new" | null>(null);
  const act = (id: number | "new", call: Promise<unknown>) => { setErr(""); setBusy(id); return call.then(() => list.reload()).catch((e) => setErr(e.message)).finally(() => setBusy(null)); };
  const add = () => act("new", api("/watches", { body: { question, workspace_id: ws.id, every_hours: every } }).then(() => setQuestion("")));
  return (
    <Page title="Standing questions" sub="A question you want kept current. It is asked again on a schedule, as you, and a change is recorded only when the passages the answer rests on, or the figures in it, are no longer the same. Standing questions are private to you.">
      <ErrorNote error={err || list.error} />
      <Card title="Keep a question current">
        <div className="flex flex-wrap items-end gap-3">
          <div className="grow min-w-64"><Field label="Question"><Input value={question} maxLength={1000} onChange={(e) => setQuestion(e.target.value)} placeholder="What is the notice period for terminating the vendor agreement?" /></Field></div>
          <Field label="Check"><Select value={every} onChange={(e) => setEvery(+e.target.value)}>{EVERY.map(([h, l]) => <option key={h} value={h}>{l}</option>)}</Select></Field>
          <Button onClick={add} busy={busy === "new"} disabled={question.trim().length < 3}>Add</Button>
        </div>
      </Card>

      {list.loading ? <Spinner /> : !list.data?.length ? <Card><Empty title="No standing question yet">Add one above. The first answer arrives in the background.</Empty></Card> : list.data.map((w) => (
        <Card key={w.id} title={w.question} action={
          <div className="flex items-center gap-2">
            {w.unseen > 0 && <Badge tone="amber">{w.unseen} new {w.unseen === 1 ? "change" : "changes"}</Badge>}
            {!w.active && <Badge tone="gray">paused</Badge>}
            <Button small variant="ghost" busy={busy === w.id} onClick={() => act(w.id, api(`/watches/${w.id}/check`, { method: "POST" }))}>Check now</Button>
            <Button small variant="ghost" onClick={() => act(w.id, api(`/watches/${w.id}`, { method: "PATCH", body: { active: !w.active } }))}>{w.active ? "Pause" : "Resume"}</Button>
            <Button small variant="ghost" onClick={() => act(w.id, api(`/watches/${w.id}`, { method: "DELETE" }))} aria-label={`Delete the standing question: ${w.question}`}>Delete</Button>
          </div>}>
          {w.error && <ErrorNote error={w.error} />}
          {w.pending ? <Spinner label="Being answered for the first time..." /> : !w.last_run ? null : (
            <>
              <p className="text-sm text-neutral-200 whitespace-pre-wrap">{w.abstained ? "The documents you can read do not answer this yet." : w.answer}</p>
              {w.sources.length > 0 && <p className="text-xs text-neutral-400 mt-2 flex flex-wrap gap-x-3">Rests on: {w.sources.map(where)}</p>}
              <p className="text-[11px] text-neutral-500 mt-2">Checked {fmtDate(w.last_run)}{w.active ? `, next ${fmtDate(w.next_run)}` : ""}</p>
            </>)}
          {w.changes.length > 0 && (
            <div className="mt-4 border-t border-neutral-800 pt-3">
              <div className="flex items-center gap-3 mb-2">
                <h3 className="text-xs font-medium text-neutral-400">Changes</h3>
                {w.unseen > 0 && <Button small variant="ghost" onClick={() => act(w.id, api(`/watches/${w.id}/seen`, { method: "POST" }))}>Mark as seen</Button>}
              </div>
              <ul className="space-y-3">
                {w.changes.map((c: J) => (
                  <li key={c.at} className="text-xs">
                    <div className="flex items-center gap-2 text-neutral-400">{fmtDate(c.at)}{c.figures_changed && <Badge tone="amber">figures changed</Badge>}</div>
                    <div className="grid md:grid-cols-2 gap-3 mt-1">
                      <div><div className="text-neutral-500">Before</div><div className="text-neutral-300 whitespace-pre-wrap">{c.before || "No answer"}</div></div>
                      <div><div className="text-neutral-500">After</div><div className="text-neutral-200 whitespace-pre-wrap">{c.after}</div></div>
                    </div>
                    {(c.added.length > 0 || c.removed.length > 0) && (
                      <div className="mt-1 text-neutral-500 flex flex-wrap gap-x-3">
                        {c.added.length > 0 && <span>Now cites: {c.added.map(where)}</span>}
                        {c.removed.length > 0 && <span>No longer cites: {c.removed.map((s: J) => `${s.filename}${s.page ? `, page ${s.page}` : ""}`).join("; ")}</span>}
                      </div>)}
                  </li>))}
              </ul>
            </div>)}
        </Card>))}
    </Page>
  );
}
