"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Spinner, Table } from "@/components/ui";
import { api, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const KIND: Record<string, string> = { secret: "Secrets and keys", card: "Card numbers", bank_account: "Bank accounts", national_id: "National IDs", email: "Email addresses", phone: "Phone numbers" };
const TONE: Record<string, "red" | "amber" | "neutral"> = { high: "red", medium: "amber", low: "neutral" };
const who = (p: J) => `${p.name || p.email} (${p.role}${p.department ? `, ${p.department}` : ""})`;

export default function Governance() {
  const { can } = useApp();
  const admin = can("admin");
  const over = useLoad<J>(admin ? "/admin/governance" : null);
  const [doc, setDoc] = useState<J | null>(null);  // the document whose readers are shown
  const [aud, setAud] = useState<J | null>(null);
  const [vis, setVis] = useState("department");
  const [name, setName] = useState("");
  const [find, setFind] = useState("");
  const found = useLoad<J[]>(admin && find.trim().length > 1 ? `/admin/users?limit=8&q=${encodeURIComponent(find)}` : null);
  const [reach, setReach] = useState<J | null>(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  if (!admin) return <Page title="Governance"><Empty title="Admins only">Ask an organization admin for access.</Empty></Page>;
  const run = async (fn: () => Promise<unknown>) => { setErr(""); setMsg(""); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const readers = (d: J, proposed = false) => run(async () => {
    setDoc(d);
    setAud(await api(`/admin/governance/documents/${d.id}/audience${proposed ? `?visibility=${vis}&department=${encodeURIComponent(name)}&group=${encodeURIComponent(name)}` : ""}`));
  });
  const scan = () => run(async () => {
    const r = await api<J>("/admin/governance/scan", { method: "POST" });
    setMsg(`Checked ${r.scanned} documents${r.remaining ? `, ${r.remaining} still to do` : ""}`);
    over.reload();
  });
  const o = over.data;
  return (
    <Page title="Governance" sub="Where sensitive data sits, who can read it, and what a permission change would do before you make it.">
      <ErrorNote error={err || over.error} />
      {msg && <div className="text-xs text-emerald-400" role="status">{msg}</div>}
      <Card title="Sensitive data found" action={o && o.unscanned > 0 ? <Button small onClick={scan}>Check {o.unscanned} older documents</Button> : undefined}>
        {!o ? <Spinner /> : (
          <>
            <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
              {Object.entries(KIND).map(([k, label]) => (
                <div key={k} className="rounded-lg border border-neutral-800 p-3">
                  <div className="text-xs text-neutral-400">{label}</div>
                  <div className="text-lg text-neutral-100">{o.totals[k].documents}</div>
                  <div className="text-[11px] text-neutral-500">documents, {o.totals[k].matches} matches</div>
                </div>))}
            </div>
            <p className="text-[11px] text-neutral-500 mt-3">{o.scanned} documents checked when they were indexed. Only counts and page numbers are kept, never the values. Patterns are validated (card and account check digits), but a pattern scan is an aid, not proof of compliance.</p>
          </>
        )}
      </Card>

      <Card title={`Exposure${o ? ` (${o.exposed_total})` : ""}`}>
        {!o ? <Spinner /> : (
          <Table empty={<Empty title="No document with secrets, card, account or ID numbers was found" />} head={["Document", "Workspace", "Found", "Readers", "Risk", ""]} rows={o.exposed.map((e: J) => [
            <Link key="d" className="text-indigo-300 hover:underline" href={`/documents/${e.id}`}>{e.filename}</Link>, e.workspace,
            <span key="f" className="text-xs">{Object.entries(e.found).map(([k, n]) => `${KIND[k]}: ${n}`).join(", ")}{e.pages.length ? ` (page ${e.pages.slice(0, 5).join(", ")})` : ""}</span>,
            `${e.readers} of ${o.people}`,
            <span key="r" title={e.why}><Badge tone={TONE[e.level]}>{e.level}</Badge> <span className="text-xs text-neutral-500">{e.why}</span></span>,
            <Button key="b" small variant="ghost" onClick={() => readers(e)}>Who can read</Button>])} />
        )}
      </Card>

      {doc && aud && (
        <Card title={`Who can read ${doc.filename}`}>
          <p className="text-sm text-neutral-300">{aud.readers} people can read it now.</p>
          <p className="text-xs text-neutral-500 mt-1">{aud.people.slice(0, 12).map(who).join("; ")}{aud.readers > 12 ? "; ..." : ""}</p>
          <form className="grid md:grid-cols-4 gap-3 items-end mt-4 pt-4 border-t border-neutral-800" onSubmit={(e) => { e.preventDefault(); readers(doc, true); }}>
            <Field label="If visibility became"><Select value={vis} onChange={(e) => setVis(e.target.value)}>{["org", "department", "group", "private"].map((v) => <option key={v}>{v}</option>)}</Select></Field>
            <Field label="Department or group name"><Input value={name} disabled={vis === "org" || vis === "private"} onChange={(e) => setName(e.target.value)} /></Field>
            <div><Button type="submit" variant="ghost">Preview the change</Button></div>
          </form>
          {aud.proposed && (
            <div className="mt-3 text-sm" role="status">
              <p className="text-neutral-300">{aud.proposed.readers} people would read it: {aud.proposed.lost_total} would lose access, {aud.proposed.gained_total} would gain it. Nothing has been changed; set the visibility on the <Link className="text-indigo-300 hover:underline" href={`/documents/${doc.id}`}>document page</Link>.</p>
              {aud.proposed.lost.length > 0 && <p className="text-xs text-neutral-500 mt-1">Lose: {aud.proposed.lost.slice(0, 12).map(who).join("; ")}</p>}
              {aud.proposed.gained.length > 0 && <p className="text-xs text-neutral-500 mt-1">Gain: {aud.proposed.gained.slice(0, 12).map(who).join("; ")}</p>}
            </div>
          )}
        </Card>
      )}

      <Card title="What can one person open">
        <Field label="Find a person by name or email"><Input className="md:w-80" value={find} onChange={(e) => setFind(e.target.value)} /></Field>
        <div className="flex flex-wrap gap-2 mt-2">
          {(found.data || []).map((u) => <Button key={u.id} small variant="ghost" onClick={() => run(async () => setReach(await api(`/admin/governance/access/${u.id}`)))}>{u.email}</Button>)}
        </div>
        {reach && (
          <div className="mt-4" role="status">
            <p className="text-sm text-neutral-300">{who(reach.user)}{reach.user.active ? "" : ", account disabled"}: {reach.sees_everything ? "an admin, who reads every document" : `${reach.sensitive_total} readable documents hold secrets, card, account or ID numbers`}.</p>
            <Table head={["Workspace", "Open to them", "Documents they can read", "Of which sensitive"]} rows={reach.workspaces.map((w: J) => [w.name + (w.restricted ? " (restricted)" : ""), w.open ? "yes" : "no", w.documents, w.sensitive])} />
            {reach.sensitive_documents.length > 0 && <p className="text-xs text-neutral-500 mt-2">{reach.sensitive_documents.slice(0, 10).map((d: J) => d.filename).join("; ")}</p>}
          </div>
        )}
      </Card>
    </Page>
  );
}
