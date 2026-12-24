"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Input, Page, Select, Spinner, Table } from "@/components/ui";
import { fmtDate, fmtMs, J, useLoad } from "@/lib/api";

const outcome = (t: J) => (t.status === "error" ? ["red", "error"] : t.abstained ? ["amber", "abstained"] : ["green", "ok"]);

function Detail({ id, close }: { id: string; close: () => void }) {
  const { data: t, error, loading } = useLoad<J>(`/traces/${id}`);
  if (loading) return <Card><Spinner /></Card>;
  if (error || !t) return <Card><ErrorNote error={error || "Trace not found"} /></Card>;
  const total = Math.max(1, t.latency_ms);
  return (
    <Card title={`Trace ${t.id}`} action={<Button small variant="ghost" onClick={close}>Close</Button>}>
      <div className="flex flex-wrap gap-2 mb-4">
        <Badge tone="indigo">{t.kind}</Badge><Badge tone={outcome(t)[0]}>{outcome(t)[1]}</Badge><Badge>{fmtMs(t.latency_ms)}</Badge>
        <Badge>{t.tokens_in} in / {t.tokens_out} out tokens</Badge><Badge>${t.cost.toFixed(5)}</Badge><Badge>confidence {(t.confidence * 100).toFixed(0)}%</Badge><Badge>{fmtDate(t.created)}</Badge>
        {t.feedback.map((f: J, i: number) => <Badge key={i} tone={f.rating > 0 ? "green" : "red"}>feedback {f.rating > 0 ? "up" : "down"}{f.comment ? `: ${f.comment}` : ""}</Badge>)}
      </div>
      <div className="text-xs text-neutral-500 mb-1">Query</div>
      <p className="text-sm text-neutral-200 mb-4 whitespace-pre-wrap">{t.query}</p>
      {t.error && <div className="mb-4"><ErrorNote error={t.error} /></div>}
      <div className="text-xs text-neutral-500 mb-2">Spans</div>
      <div className="space-y-1.5 mb-4">
        {t.spans.map((s: J, i: number) => {
          const { name, ms, ...rest } = s;
          return (
            <div key={i} className="flex items-center gap-3 text-xs">
              <span className="w-32 shrink-0 text-neutral-300">{name}</span>
              <div className="flex-1 h-2 rounded bg-neutral-800 overflow-hidden"><div className="h-full bg-indigo-500" style={{ width: `${Math.min(100, (ms / total) * 100)}%` }} /></div>
              <span className="w-16 text-right tabular-nums">{fmtMs(ms)}</span>
              <span className="w-1/3 truncate text-neutral-500" title={JSON.stringify(rest)}>{Object.entries(rest).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join("  ")}</span>
            </div>
          );
        })}
        {!t.spans.length && <div className="text-xs text-neutral-500">No spans recorded.</div>}
      </div>
      {t.answer && <><div className="text-xs text-neutral-500 mb-1">Answer</div><pre className="whitespace-pre-wrap font-sans text-sm text-neutral-300 mb-4">{t.answer}</pre></>}
      <details className="text-xs text-neutral-400"><summary className="cursor-pointer">Configuration used</summary><pre tabIndex={0} className="mt-2 overflow-x-auto">{JSON.stringify(t.config, null, 1)}</pre></details>
    </Card>
  );
}

function Traces() {
  const router = useRouter();
  const id = useSearchParams().get("id");
  const [f, setF] = useState({ q: "", kind: "", status: "" });
  const [applied, setApplied] = useState(f);
  const [offset, setOffset] = useState(0);
  const { data, error, loading, reload } = useLoad<J>(`/traces?${new URLSearchParams({ ...applied, offset: String(offset), limit: "25" })}`);
  return (
    <Page title="Traces" sub="Every request with its pipeline stages, timings, token use and outcome.">
      {id && <Detail id={id} close={() => router.replace("/traces")} />}
      <Card>
        <form className="grid md:grid-cols-4 gap-3 mb-4" onSubmit={(e) => { e.preventDefault(); setOffset(0); setApplied(f); }}>
          <div className="md:col-span-2"><Input aria-label="Search traces" placeholder="Search query, answer or error text" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} /></div>
          <Select aria-label="Type" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}><option value="">All types</option>{["chat", "agent", "research", "compare", "search", "eval"].map((k) => <option key={k}>{k}</option>)}</Select>
          <div className="flex gap-2"><Select aria-label="Status" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}><option value="">Any status</option><option>ok</option><option>error</option></Select><Button type="submit">Filter</Button></div>
        </form>
        <ErrorNote error={error} retry={reload} />
        {loading || !data ? <Spinner /> : (
          <>
            <Table head={["When", "Type", "Query", "Latency", "Tokens", "Outcome"]}
              rows={data.traces.map((t: J) => [fmtDate(t.created), <Badge key="k" tone="indigo">{t.kind}</Badge>,
                <button key="q" className="text-left hover:text-indigo-300 line-clamp-1" onClick={() => router.replace(`/traces?id=${t.id}`)}>{t.query || "(empty)"}</button>,
                fmtMs(t.latency_ms), t.tokens_in + t.tokens_out, <Badge key="o" tone={outcome(t)[0]}>{outcome(t)[1]}</Badge>])}
              empty={<Empty title="No traces match">Requests appear here as soon as they finish.</Empty>} />
            {data.total > 25 && (
              <div className="flex items-center justify-end gap-3 mt-4 text-xs text-neutral-400">
                {offset + 1}-{Math.min(offset + 25, data.total)} of {data.total}
                <Button small variant="ghost" disabled={!offset} onClick={() => setOffset(offset - 25)}>Previous</Button>
                <Button small variant="ghost" disabled={offset + 25 >= data.total} onClick={() => setOffset(offset + 25)}>Next</Button>
              </div>
            )}
          </>
        )}
      </Card>
    </Page>
  );
}

export default function TracesPage() {
  return <Suspense fallback={<Spinner />}><Traces /></Suspense>;
}
