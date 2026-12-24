"use client";
import Link from "next/link";
import { Badge, Bars, Card, Empty, ErrorNote, Page, Progress, Spinner, Stat, statusTone, Table } from "@/components/ui";
import { fmtDate, fmtMs, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

export default function Dashboard() {
  const { ws } = useApp();
  const { data: d, error, loading, reload } = useLoad<J>(`/dashboard?workspace_id=${ws.id}`, 4000, (x) => x.by_status.processing + x.by_status.queued > 0);
  if (loading) return <Spinner />;
  if (error || !d) return <Page title="Dashboard"><ErrorNote error={error} retry={reload} /></Page>;
  const quota = [["Documents", d.quota.docs], ["Storage (MB)", d.quota.storage_mb], ["Queries, last 24h", d.quota.queries_today]] as [string, [number, number]][];
  return (
    <Page title="Dashboard" sub={`Workspace: ${d.workspace}`}>
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <Stat label="Documents" value={d.documents} sub={`${d.by_status.ready} ready · ${d.by_status.processing + d.by_status.queued} processing · ${d.by_status.failed} failed`} />
        <Stat label="Indexed chunks" value={d.chunks} sub={`${d.pages} pages / slides / sheets`} />
        <Stat label="Your conversations" value={d.sessions} />
        <Stat label="Queries, last 24h" value={d.quota.queries_today[0]} sub={`limit ${d.quota.queries_today[1]}`} />
      </div>
      <div className="grid lg:grid-cols-3 gap-4">
        <Card title="Recent documents" className="lg:col-span-2" action={<Link href="/knowledge" className="text-xs text-indigo-400 hover:underline">Manage</Link>}>
          <Table head={["Name", "Status", "Chunks", "Uploaded"]}
            rows={d.recent_documents.map((x: J) => [<Link key="n" href={`/documents/${x.id}`} className="text-indigo-300 hover:underline">{x.filename}</Link>,
              <Badge key="s" tone={statusTone(x.status)}>{x.status}</Badge>, x.n_chunks, fmtDate(x.created)])}
            empty={<Empty title="No documents yet">Upload PDFs, Office files, spreadsheets, web pages or images in the <Link href="/knowledge" className="text-indigo-400 underline">knowledge base</Link>.</Empty>} />
        </Card>
        <div className="space-y-4">
          <Card title="Organization quota">
            <div className="space-y-3">
              {quota.map(([label, [used, max]]) => (
                <div key={label}>
                  <div className="flex justify-between text-xs mb-1"><span className="text-neutral-400">{label}</span><span className="tabular-nums text-neutral-300">{used} / {max}</span></div>
                  <Progress value={max ? used / max : 0} label={label} />
                </div>
              ))}
            </div>
          </Card>
          <Card title="Content types">
            {Object.keys(d.by_type).length ? <Bars data={Object.entries(d.by_type).map(([label, value]) => ({ label: "." + label, value: value as number }))} /> : <div className="text-xs text-neutral-500">Nothing indexed yet.</div>}
          </Card>
        </div>
      </div>
      <Card title="Recent activity" action={<Link href="/traces" className="text-xs text-indigo-400 hover:underline">All traces</Link>}>
        <Table head={["When", "Type", "Query", "Latency", "Result"]}
          rows={d.recent_queries.map((t: J) => [fmtDate(t.created), <Badge key="k" tone="indigo">{t.kind}</Badge>,
            <Link key="q" href={`/traces?id=${t.id}`} className="hover:text-indigo-300 line-clamp-1">{t.query}</Link>, fmtMs(t.latency_ms),
            <Badge key="r" tone={t.status === "error" ? "red" : t.abstained ? "amber" : "green"}>{t.status === "error" ? "error" : t.abstained ? "abstained" : "answered"}</Badge>])}
          empty={<Empty title="No queries yet">Ask a question in <Link href="/chat" className="text-indigo-400 underline">Chat</Link> to see it traced here.</Empty>} />
      </Card>
    </Page>
  );
}
