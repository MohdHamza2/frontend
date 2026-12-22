"use client";
import { useState } from "react";
import { Bars, Card, Empty, ErrorNote, Page, Select, Spinner, Stat, Table } from "@/components/ui";
import { fmtMs, J, useLoad } from "@/lib/api";

const usd = (n: number) => `$${n.toFixed(n < 1 ? 4 : 2)}`;

export default function Analytics() {
  const [days, setDays] = useState(14);
  const { data: d, error, loading, reload } = useLoad<J>(`/analytics/summary?days=${days}`);
  return (
    <Page title="Usage and cost" sub="Requests, latency, tokens and model cost from recorded traces. Evaluation runs are excluded."
      action={<Select aria-label="Period" className="w-40" value={days} onChange={(e) => setDays(Number(e.target.value))}>{[1, 7, 14, 30, 90].map((n) => <option key={n} value={n}>Last {n} day{n > 1 ? "s" : ""}</option>)}</Select>}>
      <ErrorNote error={error} retry={reload} />
      {loading || !d ? <Spinner /> : !d.requests ? <Empty title="No activity in this period">Queries made in Chat, Research, Compare and Search explorer are counted here.</Empty> : (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <Stat label="Requests" value={d.requests} sub={`${d.errors} errors`} />
            <Stat label="Latency p50 / p95" value={fmtMs(d.latency_p50)} sub={`p95 ${fmtMs(d.latency_p95)}`} />
            <Stat label="Tokens" value={(d.tokens_in + d.tokens_out).toLocaleString()} sub={`${d.tokens_in.toLocaleString()} in · ${d.tokens_out.toLocaleString()} out`} />
            <Stat label="Model cost" value={usd(d.cost)} sub={`${usd(d.cost_per_successful_answer)} per successful answer`} />
            <Stat label="Abstain rate" value={`${(d.abstain_rate * 100).toFixed(0)}%`} sub="of answer requests" />
            <Stat label="Avg confidence" value={`${(d.avg_confidence * 100).toFixed(0)}%`} sub="answered requests" />
            <Stat label="Feedback" value={`${d.feedback.up} up`} sub={`${d.feedback.down} down`} />
          </div>
          <div className="grid lg:grid-cols-2 gap-4">
            <Card title="Requests per day"><Bars data={d.series.map((s: J) => ({ label: s.day, value: s.requests }))} /></Card>
            <Card title="Median latency per day"><Bars data={d.series.map((s: J) => ({ label: s.day, value: s.p50 }))} fmt={fmtMs} /></Card>
            <Card title="Requests by type"><Bars data={Object.entries(d.by_kind).map(([label, value]) => ({ label, value: value as number }))} /></Card>
            <Card title="Tokens per day"><Bars data={d.series.map((s: J) => ({ label: s.day, value: s.tokens }))} fmt={(n) => n.toLocaleString()} /></Card>
          </div>
          <Card title="Time by pipeline stage">
            <Table head={["Stage", "Calls", "Average", "p95"]} rows={d.stages.map((s: J) => [s.name, s.calls, fmtMs(s.avg_ms), fmtMs(s.p95_ms)])} />
          </Card>
          {d.cost === 0 && <p className="text-[11px] text-neutral-500">Cost is 0 because the model prices (LLM_PRICE_IN / LLM_PRICE_OUT per million tokens) are unset, which is correct for a local model.</p>}
        </>
      )}
    </Page>
  );
}
