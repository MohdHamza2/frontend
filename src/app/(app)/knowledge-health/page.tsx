"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Page, Spinner, Table } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const TILES: [string, string][] = [["gaps", "Questions with no answer"], ["conflicts", "Possible disagreements"], ["expired", "Documents past a date they state"],
  ["outdated_answers", "Answers whose source changed"], ["duplicates", "Same file under two names"]];
const doc = (d: J) => <Link className="text-indigo-300 hover:underline" href={`/documents/${d.doc_id}${d.page ? `?page=${d.page}` : ""}`}>{d.filename}{d.page ? `, page ${d.page}` : ""}</Link>;

export default function Health() {
  const { ws, can } = useApp();
  const admin = can("admin");
  const rep = useLoad<J>(admin ? `/knowledge/health?workspace_id=${ws.id}` : null, 2000, (d) => d.latest?.status === "running");
  const [deep, setDeep] = useState(false);
  const [err, setErr] = useState("");
  if (!admin) return <Page title="Knowledge health"><Empty title="Admins only">The report includes questions other people asked, so it is for organization admins.</Empty></Page>;
  const run = () => { setErr(""); api(`/knowledge/health?workspace_id=${ws.id}&deep=${deep}`, { method: "POST" }).then(() => rep.reload()).catch((e) => setErr(e.message)); };
  const running = rep.data?.latest?.status === "running";
  const d = rep.data?.last_done?.data;
  return (
    <Page title="Knowledge health" sub="What this workspace could not answer, where its documents disagree, what has passed its date, and which answers rest on text that has changed. Findings are leads to check, not verdicts.">
      <ErrorNote error={err || rep.error || (rep.data?.latest?.status === "failed" ? `The last report failed: ${rep.data.latest.error}` : "")} />
      <Card title="Report" action={
        <div className="flex items-center gap-3">
          <label className="text-xs text-neutral-400 flex items-center gap-1.5"><input type="checkbox" checked={deep} onChange={(e) => setDeep(e.target.checked)} />Also ask the language model (slower)</label>
          <Button small onClick={run} disabled={running}>{running ? "Working..." : "Run a check now"}</Button>
        </div>}>
        {rep.loading ? <Spinner /> : !d ? <Empty title={running ? "The first report is being worked out" : "No report yet"}>Run a check to see what needs attention in {rep.data?.workspace}.</Empty> : (
          <>
            <div className="grid grid-cols-2 md:grid-cols-5 gap-3" role="status">
              {TILES.map(([k, label]) => (
                <div key={k} className="rounded-lg border border-neutral-800 p-3"><div className="text-xs text-neutral-400">{label}</div><div className="text-lg text-neutral-100">{d.summary[k]}</div></div>))}
            </div>
            <p className="text-[11px] text-neutral-500 mt-3">Checked {fmtDate(rep.data!.last_done.created)}: {d.scanned.documents} documents, {d.scanned.passages_compared} of {d.scanned.passages_with_figures} {d.scanned.pairs_on_topic == null ? "passages that state a figure" : "passages"} compared with their nearest neighbours in other documents{d.scanned.passages_compared < d.scanned.passages_with_figures ? " (the time allowed ran out)" : ""}{d.scanned.pairs_on_topic == null ? "" : `, ${d.scanned.pairs_read} of ${d.scanned.pairs_on_topic} similar pairs read for contradictions in words${d.scanned.pairs_likely ? `; ${d.scanned.pairs_likely} looked likely and ${d.scanned.pairs_asked ?? 0} of them were put to the language model, which has to agree` : ""}`}{d.scanned.deep ? ", closest pairs read by the language model" : ""}, in {(d.took_ms / 1000).toFixed(1)} s. A webhook on the event knowledge.report receives this summary on a schedule.</p>
          </>
        )}
      </Card>

      {d && (
        <>
          <Card title="Questions nobody could answer (last 30 days)">
            <Table empty={<Empty title="Every question found evidence" />} head={["Question", "Asked", "People", "Last asked"]} rows={d.gaps.map((g: J) => [
              <div key="q"><div className="text-neutral-200">{g.question}</div>{g.also.length > 0 && <div className="text-xs text-neutral-500">Also: {g.also.join(" | ")}</div>}</div>, g.asked, g.people, fmtDate(g.last_asked)])} />
          </Card>
          <Card title="Documents that may disagree">
            <Table empty={<Empty title="No two documents state the same thing with different figures" />} head={["One document says", "Another says", "Found by"]} rows={d.conflicts.map((c: J) => [
              <div key="a" className="text-xs"><div className="text-neutral-200">{c.a_text}</div>{doc(c.a)}</div>,
              <div key="b" className="text-xs"><div className="text-neutral-200">{c.b_text}</div>{doc(c.b)}</div>,
              <Badge key="h" tone={c.how.startsWith("same") ? "amber" : "indigo"}>{c.how}</Badge>])} />
          </Card>
          <Card title="Documents past a date they state">
            <Table empty={<Empty title="No document states an expiry or review date that has passed" />} head={["Document", "It says", "Date"]} rows={d.expired.map((e: J) => [doc(e), <span key="s" className="text-xs">{e.says}</span>, e.date])} />
          </Card>
          <Card title="Answers whose source has changed (last 90 days)">
            <Table empty={<Empty title="No answer quoted a passage that has since changed or been deleted" />} head={["Question", "Asked by", "Answered", "What changed"]} rows={d.outdated_answers.map((a: J) => [
              a.question, a.asked_by, fmtDate(a.answered),
              <div key="c" className="text-xs space-y-1">
                {a.changed.map((c: J, i: number) => <div key={i}><span className="text-neutral-300">{c.filename} v{c.version}</span> no longer says: <span className="text-neutral-500">{c.no_longer_says.join(" ")}</span></div>)}
                {a.deleted.length > 0 && <div>Deleted: {a.deleted.join(", ")}</div>}
              </div>])} />
          </Card>
          {d.duplicates.length > 0 && (
            <Card title="The same file under two names">
              <ul className="text-xs text-neutral-300 space-y-1">{d.duplicates.map((g: J, i: number) => <li key={i}>{g.files.map((f: J) => f.filename).join(" = ")}</li>)}</ul>
            </Card>
          )}
        </>
      )}
    </Page>
  );
}
