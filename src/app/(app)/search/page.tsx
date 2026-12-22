"use client";
import { Search } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Toggle } from "@/components/ui";
import { api, fmtMs, J } from "@/lib/api";
import { useApp } from "@/lib/app";

const STAGES: [string, string][] = [["dense", "Dense (embeddings)"], ["sparse", "Sparse (BM25)"], ["fused", "Fused (RRF)"], ["reranked", "Reranked (cross-encoder)"]];
const FLAGS: [string, string][] = [["rerank", "Rerank"], ["rewrite", "Query rewrite"], ["expand", "Expansion"], ["hyde", "HyDE"], ["decompose", "Decompose"], ["dynamic_k", "Dynamic top-K"], ["graph", "Graph"]];

function Hits({ hits }: { hits: J[] }) {
  if (!hits?.length) return <div className="text-xs text-neutral-500">No results at this stage.</div>;
  return (
    <ol className="space-y-2">
      {hits.slice(0, 10).map((h, i) => (
        <li key={h.chunk_id + i} className="border border-neutral-800 rounded-lg p-2.5 bg-neutral-950/50">
          <div className="flex items-center justify-between gap-2 text-[11px] mb-1">
            <span className="text-neutral-400 truncate">{i + 1}. {h.filename || "?"}{h.page ? ` · p.${h.page}` : ""}</span>
            <span className="tabular-nums text-indigo-300 shrink-0">{(h.rerank ?? h.score)?.toFixed(4)}</span>
          </div>
          <p className="text-xs text-neutral-300 line-clamp-4 whitespace-pre-wrap">{h.text}</p>
        </li>
      ))}
    </ol>
  );
}

export default function SearchExplorer() {
  const { ws } = useApp();
  const [query, setQuery] = useState("");
  const [cfg, setCfg] = useState<J>({ ...ws.settings });
  const [out, setOut] = useState<J | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const go = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr("");
    try { setOut(await api("/search/explore", { body: { query, workspace_id: ws.id, config: cfg } })); } catch (x) { setErr((x as Error).message); }
    setBusy(false);
  };
  return (
    <Page title="Search explorer" sub="See what each retrieval stage returns for a query, without calling the answer model.">
      <Card>
        <form onSubmit={go} className="space-y-4">
          <div className="flex gap-2">
            <Input required aria-label="Query" placeholder="Type a query..." value={query} onChange={(e) => setQuery(e.target.value)} maxLength={2000} />
            <Button type="submit" busy={busy}><Search className="w-4 h-4" />Search</Button>
          </div>
          <div className="grid md:grid-cols-4 gap-4">
            <Field label="Mode"><Select value={cfg.mode} onChange={(e) => setCfg({ ...cfg, mode: e.target.value })}><option>hybrid</option><option>dense</option><option>sparse</option></Select></Field>
            <Field label="Top K"><Input type="number" min={1} max={20} value={cfg.top_k} onChange={(e) => setCfg({ ...cfg, top_k: Number(e.target.value) })} /></Field>
            <Field label="Candidates"><Input type="number" min={5} max={100} value={cfg.candidate_k} onChange={(e) => setCfg({ ...cfg, candidate_k: Number(e.target.value) })} /></Field>
            <Field label="Min rerank score"><Input type="number" step={0.001} min={0} max={1} value={cfg.min_score} onChange={(e) => setCfg({ ...cfg, min_score: Number(e.target.value) })} /></Field>
          </div>
          <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3">
            {FLAGS.map(([k, label]) => <Toggle key={k} label={label} checked={!!cfg[k]} onChange={(v) => setCfg({ ...cfg, [k]: v })} />)}
          </div>
          <p className="text-[11px] text-neutral-500">These settings apply to this search only. Rewrite, expansion, HyDE and decompose each call the language model.</p>
        </form>
      </Card>
      <ErrorNote error={err} />
      {!out ? <Empty title="Run a query to inspect retrieval" /> : (
        <>
          <Card title="Query understanding" action={<Link href={`/traces?id=${out.trace_id}`} className="text-xs text-indigo-400 hover:underline">Open trace</Link>}>
            <div className="flex flex-wrap gap-2 mb-3"><Badge tone="indigo">class: {out.class}</Badge>{out.spans.map((s: J, i: number) => <Badge key={i}>{s.name} {fmtMs(s.ms)}</Badge>)}</div>
            <div className="text-xs text-neutral-400 space-y-1">
              <div>Searched as: <span className="text-neutral-200">{out.query}</span></div>
              {out.queries.length > 1 && <div>All queries: {out.queries.join(" | ")}</div>}
              {out.facts?.length > 0 && <div>Graph facts: {out.facts.join("; ")}</div>}
            </div>
          </Card>
          <div className="grid md:grid-cols-2 xl:grid-cols-4 gap-4">
            {STAGES.map(([k, label]) => <Card key={k} title={`${label} (${out.stages[k]?.length ?? 0})`}><Hits hits={out.stages[k]} /></Card>)}
          </div>
          <Card title={`Final context sent to the model (${out.final.length})`}>
            {out.final.length ? <Hits hits={out.final} /> : <div className="text-sm text-amber-400">Nothing passed the relevance threshold, so the assistant would abstain.</div>}
          </Card>
        </>
      )}
    </Page>
  );
}
