"use client";
import { Play, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Progress, Select, Spinner, statusTone, Table, Textarea, Toggle } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";
import { Tuning } from "./Tuning";

const SAMPLE = JSON.stringify([{ question: "How many days of annual leave do employees get?", expected: "24 days", qtype: "ordinary", gold: [{ filename: "hr_leave_policy.pdf", page: 1 }] },
  { question: "What is the CEO's favourite colour?", expected: "", qtype: "unanswerable", gold: [] }], null, 1);
const METRICS: [string, string][] = [["recall@5", "Recall@5"], ["precision@5", "Precision@5"], ["mrr", "MRR"], ["ndcg@5", "nDCG@5"], ["abstention_accuracy", "Abstention accuracy"],
  ["false_abstain_rate", "False abstain rate"], ["unanswerable_abstain_rate", "Unanswerable abstained"], ["citation_correctness", "Citation correctness"], ["claim_support", "Claims supported"], ["citation_precision", "Citation precision"],
  ["answer_f1", "Answer F1"], ["answer_exact", "Expected answer present"], ["faithfulness", "Faithfulness (judge)"], ["answer_relevance", "Answer relevance (judge)"], ["correctness", "Correctness (judge)"],
  ["retrieval_ms_p50", "Retrieval p50 (ms)"], ["retrieval_ms_p95", "Retrieval p95 (ms)"], ["generation_ms_avg", "Generation avg (ms)"], ["tokens_in", "Tokens in"], ["tokens_out", "Tokens out"],
  ["cost_usd", "Cost (USD)"], ["cost_per_successful_answer", "Cost per successful answer"]];
const num = (v: unknown) => (typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toFixed(3)) : "-");

export default function Evals() {
  const { ws, can } = useApp();
  const datasets = useLoad<J[]>("/evals/datasets");
  const runs = useLoad<J[]>("/evals/runs", 2000, (rs) => rs.some((r) => ["queued", "running"].includes(r.status)));
  const [ds, setDs] = useState<J>({ id: 0, name: "", items: SAMPLE });
  const [run, setRun] = useState<J>({ dataset_id: "", name: "", mode: "hybrid", rerank: true, generate: false, judge: false });
  const [picked, setPicked] = useState<number[]>([]);
  const [detail, setDetail] = useState<J | null>(null);
  const [err, setErr] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const write = can("write");
  const guard = async (fn: () => Promise<unknown>) => { setErr(""); try { await fn(); } catch (e) { setErr((e as Error).message); } };

  const saveDataset = () => guard(async () => {
    const parsed = JSON.parse(ds.items);
    const items = Array.isArray(parsed) ? parsed : parsed.items;
    if (!Array.isArray(items)) throw new Error("Items must be a JSON array of questions");
    await api(ds.id ? `/evals/datasets/${ds.id}` : "/evals/datasets", { method: ds.id ? "PUT" : "POST", body: { name: ds.name, workspace_id: ws.id, items } });
    setDs({ id: 0, name: "", items: SAMPLE });
    datasets.reload();
  });
  const editDataset = (id: number) => guard(async () => { const d = await api(`/evals/datasets/${id}`); setDs({ id, name: d.name, items: JSON.stringify(d.items, null, 1) }); });
  const startRun = () => guard(async () => {
    const { dataset_id, name, ...config } = run;
    await api("/evals/runs", { body: { dataset_id: Number(dataset_id), name, config } });
    setRun({ ...run, name: "" });
    runs.reload();
  });
  const cmp = (runs.data || []).filter((r) => picked.includes(r.id));
  const dsName = (id: number) => datasets.data?.find((d) => d.id === id)?.name || `#${id}`;

  return (
    <Page title="Evaluation studio" sub="Benchmark retrieval and answers against question sets with known evidence, and compare configurations.">
      <ErrorNote error={err || datasets.error || runs.error} />
      <div className="grid lg:grid-cols-2 gap-4">
        <Card title="Benchmark datasets">
          {datasets.loading ? <Spinner /> : (
            <Table head={["Name", "Questions", "Types", ""]}
              rows={(datasets.data || []).map((d) => [d.name, d.n, <div key="t" className="flex flex-wrap gap-1">{d.types.map((t: string) => <Badge key={t}>{t}</Badge>)}</div>,
                write && d.mine && <div key="a" className="flex gap-1 justify-end"><Button small variant="ghost" onClick={() => editDataset(d.id)}>Edit</Button>
                  <Button small variant="danger" aria-label={`Delete ${d.name}`} onClick={() => window.confirm(`Delete dataset ${d.name} and its runs?`) && guard(async () => { await api(`/evals/datasets/${d.id}`, { method: "DELETE" }); datasets.reload(); runs.reload(); })}><Trash2 className="w-3.5 h-3.5" /></Button></div>])}
              empty={<Empty title="No datasets yet">Create one on the right, or import a JSON file such as backend/benchmarks/benchmark.json.</Empty>} />
          )}
        </Card>
        {write && (
          <Card title={ds.id ? "Edit dataset" : "New dataset"} action={<>
            <input ref={fileRef} type="file" accept=".json,application/json" className="hidden" onChange={async (e) => { const f = e.target.files?.[0]; if (f) setDs({ ...ds, name: ds.name || f.name.replace(/\.json$/, ""), items: await f.text() }); e.target.value = ""; }} />
            <Button small variant="ghost" onClick={() => fileRef.current?.click()}><Upload className="w-3.5 h-3.5" />Import JSON</Button></>}>
            <div className="space-y-3">
              <Field label="Name"><Input value={ds.name} onChange={(e) => setDs({ ...ds, name: e.target.value })} /></Field>
              <Field label="Questions (JSON)" hint='Each item: question, expected (optional), qtype, gold: [{"filename", "page"?}] or [{"contains"}]. Empty gold means the question is unanswerable.'>
                <Textarea rows={9} spellCheck={false} value={ds.items} onChange={(e) => setDs({ ...ds, items: e.target.value })} /></Field>
              <div className="flex gap-2"><Button disabled={!ds.name.trim()} onClick={saveDataset}>{ds.id ? "Save changes" : "Create dataset"}</Button>
                {ds.id > 0 && <Button variant="ghost" onClick={() => setDs({ id: 0, name: "", items: SAMPLE })}>Cancel</Button>}</div>
            </div>
          </Card>
        )}
      </div>

      {write && (
        <Card title="Start an evaluation run">
          <div className="grid md:grid-cols-4 gap-4 items-end">
            <Field label="Dataset"><Select value={run.dataset_id} onChange={(e) => setRun({ ...run, dataset_id: e.target.value })}><option value="">Choose...</option>{(datasets.data || []).filter((d) => d.mine).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</Select></Field>
            <Field label="Run name"><Input placeholder="e.g. hybrid + rerank" value={run.name} onChange={(e) => setRun({ ...run, name: e.target.value })} /></Field>
            <Field label="Retrieval mode"><Select value={run.mode} onChange={(e) => setRun({ ...run, mode: e.target.value })}><option>hybrid</option><option>dense</option><option>sparse</option></Select></Field>
            <Button disabled={!run.dataset_id || !run.name.trim()} onClick={startRun}><Play className="w-4 h-4" />Run</Button>
          </div>
          <div className="grid md:grid-cols-3 gap-3 mt-4">
            <Toggle label="Rerank" checked={run.rerank} onChange={(v) => setRun({ ...run, rerank: v })} />
            <Toggle label="Generate answers" hint="Calls the language model per question" checked={run.generate} onChange={(v) => setRun({ ...run, generate: v, judge: v && run.judge })} />
            <Toggle label="LLM judge" hint="Faithfulness, relevance, correctness" checked={run.judge} disabled={!run.generate} onChange={(v) => setRun({ ...run, judge: v })} />
          </div>
        </Card>
      )}

      <Tuning datasets={datasets.data || []} onDatasets={datasets.reload} />

      <Card title="Runs" action={<span className="text-xs text-neutral-500">Tick two or more to compare</span>}>
        {runs.loading ? <Spinner /> : (
          <Table head={["", "Run", "Dataset", "Status", "Recall@5", "MRR", "Abstention acc.", "Started", ""]}
            rows={(runs.data || []).map((r) => [
              <input key="c" type="checkbox" aria-label={`Compare ${r.name}`} checked={picked.includes(r.id)} onChange={(e) => setPicked(e.target.checked ? [...picked, r.id] : picked.filter((x) => x !== r.id))} />,
              <button key="n" className="text-indigo-300 hover:underline text-left" onClick={() => guard(async () => setDetail(await api(`/evals/runs/${r.id}`)))}>{r.name}</button>,
              dsName(r.dataset_id),
              <div key="s" className="w-28"><Badge tone={statusTone(r.status)}>{r.status}</Badge>{r.status === "running" && <div className="mt-1.5"><Progress value={r.progress} /></div>}
                {r.error && <div className="text-[11px] text-red-400 mt-1">{r.error}</div>}</div>,
              num(r.metrics["recall@5"]), num(r.metrics.mrr), num(r.metrics.abstention_accuracy), fmtDate(r.created),
              write && <Button key="d" small variant="danger" aria-label={`Delete run ${r.name}`} onClick={() => guard(async () => { await api(`/evals/runs/${r.id}`, { method: "DELETE" }); setPicked(picked.filter((x) => x !== r.id)); runs.reload(); })}><Trash2 className="w-3.5 h-3.5" /></Button>])}
            empty={<Empty title="No runs yet">Start a run above to get a measured baseline before changing settings.</Empty>} />
        )}
      </Card>

      {cmp.length >= 2 && (
        <Card title="Run comparison">
          <Table head={["Metric", ...cmp.map((r) => r.name), cmp.length === 2 ? "Change" : ""]}
            rows={METRICS.filter(([k]) => cmp.some((r) => typeof r.metrics[k] === "number")).map(([k, label]) => {
              const [a, b] = cmp.map((r) => r.metrics[k]);
              const d = cmp.length === 2 && typeof a === "number" && typeof b === "number" ? b - a : null;
              return [label, ...cmp.map((r) => num(r.metrics[k])), d === null ? "" : <span key="d" className="tabular-nums text-neutral-400">{d > 0 ? "+" : ""}{num(d)}</span>];
            })} />
        </Card>
      )}

      {detail && (
        <Card title={`Run: ${detail.name}`} action={<Button small variant="ghost" onClick={() => setDetail(null)}>Close</Button>}>
          <div className="flex flex-wrap gap-2 mb-4">{Object.entries(detail.config).map(([k, v]) => <Badge key={k}>{k}: {String(v)}</Badge>)}</div>
          <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-x-6 gap-y-1 text-xs mb-5">
            {METRICS.filter(([k]) => typeof detail.metrics[k] === "number").map(([k, label]) => <div key={k} className="flex justify-between border-b border-neutral-800/60 py-1"><span className="text-neutral-500">{label}</span><span className="tabular-nums text-neutral-200">{num(detail.metrics[k])}</span></div>)}
          </div>
          {detail.metrics.reliability && (
            <div className="mb-5 text-xs text-neutral-400 space-y-1">
              <div className="text-neutral-200">Reliability cut, from the {detail.metrics.reliability.answers_marked} answers of this run that could be marked right or wrong ({detail.metrics.reliability.wrong} wrong)</div>
              {Object.entries(detail.metrics.reliability.cuts as J).map(([t, c]) => (
                <div key={t}>
                  At most {Math.round(+t * 100)}% wrong: {c ? <>rely on answers with confidence from <span className="text-neutral-200 tabular-nums">{c.cut}</span> up ({Math.round(c.share_accepted * 100)}% of answers; {c.wrong} of {c.accepted} wrong here)</> : "cannot be promised from this run: too few marked answers, or confidence does not separate right from wrong well enough"}
                </div>
              ))}
              <div className="text-neutral-500">Each holds with 90% certainty for questions like these. To mark answers below a cut, enter it as the reliability cut under Settings.</div>
            </div>
          )}
          {detail.metrics.by_type && <div className="mb-5"><Table head={["Question type", "N", "Recall@5", "MRR", "Abstention acc."]}
            rows={Object.entries(detail.metrics.by_type as J).map(([t, m]) => [t, m.n, num(m["recall@5"]), num(m.mrr), num(m.abstention_accuracy)])} /></div>}
          <Table head={["Question", "Type", "Recall@5", "RR", "Outcome", "Top result", "Answer"]}
            rows={detail.results.map((x: J) => [<div key="q" className="min-w-56">{x.question}</div>, x.qtype, num(x["recall@5"]), num(x.mrr),
              <Badge key="o" tone={x.abstain_correct ? "green" : "red"}>{x.abstained ? "abstained" : "answered"}{x.abstain_correct ? "" : " (wrong)"}</Badge>,
              x.retrieved[0] ? `${x.retrieved[0].filename}${x.retrieved[0].page ? ` p.${x.retrieved[0].page}` : ""}` : "-",
              <div key="a" className="max-w-md text-xs text-neutral-400 line-clamp-3">{x.answer || "-"}</div>])}
            empty={detail.results_hidden
              ? <Empty title="Per-question rows are private">They contain answers retrieved with the permissions of whoever started the run. That person and admins can see them.</Empty>
              : <Empty title="No results recorded yet" />} />
        </Card>
      )}
    </Page>
  );
}
