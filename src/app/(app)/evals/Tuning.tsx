"use client";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Progress, Select, Table } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const MIN = 20;
const label = (c: J) => `${c.mode} search, reranking ${c.rerank ? "on" : "off"}, refuse on thin evidence ${c.dynamic_k ? "on" : "off"}`;
const n3 = (v: unknown) => (typeof v === "number" ? v.toFixed(3) : "-");

/** Tries the retrieval settings on one dataset and says whether a change holds up on questions it was not picked on. */
export function Tuning({ datasets, onDatasets }: { datasets: J[]; onDatasets: () => void }) {
  const { ws, can } = useApp();
  const runs = useLoad<J[]>("/evals/runs?tune=true", 2000, (rs) => rs.some((r) => ["queued", "running"].includes(r.status)));
  const [pick, setPick] = useState("");
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  const guard = async (fn: () => Promise<unknown>) => { setErr(""); setNote(""); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const usable = datasets.filter((d) => d.mine && d.n >= MIN && d.workspace_id === ws.id);
  const last = runs.data?.find((r) => usable.some((d) => d.id === r.dataset_id)) || runs.data?.[0];
  const m = last?.metrics || {};
  const busy = !!last && ["queued", "running"].includes(last.status);
  return (
    <Card title="Tune retrieval" action={can("admin") && (
      <Button small variant="ghost" onClick={() => guard(async () => { const d = await api("/evals/datasets/from-feedback", { body: { workspace_id: ws.id } }); setNote(`Made the dataset "${d.name}" with ${d.n} questions.`); onDatasets(); })}>
        Make a dataset from liked answers</Button>)}>
      <ErrorNote error={err || runs.error || (last?.status === "failed" ? `The last tuning run failed: ${last.error}` : "")} />
      <p className="text-xs text-neutral-400 mb-3">Tries 12 combinations of search mode, reranking and the refusal threshold on one dataset. The best is picked on half of the questions and must hold up on the other half before it is recommended. Nothing changes until an admin applies it.</p>
      <div className="flex flex-wrap items-end gap-3">
        <label className="text-xs text-neutral-400">Dataset (at least {MIN} questions, your own)
          <Select value={pick} onChange={(e) => setPick(e.target.value)}>
            <option value="">Choose...</option>
            {usable.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.n})</option>)}
          </Select>
        </label>
        <Button small disabled={!pick || busy || !can("write")} onClick={() => guard(async () => { await api(`/evals/datasets/${pick}/tune`, { method: "POST" }); runs.reload(); })}>{busy ? "Working..." : "Find better settings"}</Button>
      </div>
      {note && <p className="text-xs text-emerald-300 mt-2" role="status">{note}</p>}
      {busy && <div className="mt-4"><Progress value={last!.progress} /></div>}
      {last?.status === "done" && (
        <div className="mt-4 space-y-3">
          <div className="rounded-lg border border-neutral-800 p-3 text-sm" role="status">
            {m.recommend ? (
              <div className="flex flex-wrap items-center gap-3">
                <span className="text-neutral-100">Recommended: {label(m.recommend)}.</span>
                <span className="text-xs text-neutral-400">Held-out score {m.gain >= 0 ? "+" : ""}{n3(m.gain)}, median {m.ms_before} ms to {m.ms_after} ms.</span>
                {can("admin") && <Button small onClick={() => guard(async () => { await api(`/workspaces/${ws.id}`, { method: "PATCH", body: { settings: m.recommend } }); setNote("Applied to this workspace. Settings shows the new values."); })}>Apply to this workspace</Button>}
              </div>
            ) : (
              <div><span className="text-neutral-100">No change recommended.</span> <span className="text-xs text-neutral-400">{(m.why_not || []).join(" ")}</span></div>
            )}
            <div className="text-[11px] text-neutral-500 mt-1">{last.name}, {fmtDate(last.updated)}. {m.note}</div>
          </div>
          <Table head={["Settings", "Tuning half", "Held-out half", "Recall@5", "Right refusals", "Median ms"]} empty={<Empty title="No results" />}
            rows={(last.results || []).map((c: J, i: number) => [
              <div key="s" className="flex flex-wrap items-center gap-2 text-xs">{label(c.config)}{c.current && <Badge>current</Badge>}{i === m.best && <Badge tone="indigo">best on tuning half</Badge>}</div>,
              n3(c.tune.score), n3(c.holdout.score), n3(c.holdout["recall@5"]), n3(c.holdout.right_refusals), c.holdout.ms])} />
        </div>
      )}
    </Card>
  );
}
