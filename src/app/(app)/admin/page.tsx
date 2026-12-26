"use client";
import { UserPlus } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Spinner, Table } from "@/components/ui";
import { api, fmtDate, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const ROLES = ["viewer", "editor", "admin"];
const BLANK = { email: "", name: "", password: "", role: "viewer", department: "general" };

export default function Admin() {
  const { user, can } = useApp();
  const admin = can("admin");
  const [find, setFind] = useState("");
  const [shown, setShown] = useState(50);  // an organization can hold hundreds of accounts: page them instead of rendering every row
  const users = useLoad<J[]>(admin ? `/admin/users?limit=${shown}&q=${encodeURIComponent(find)}` : null);
  const org = useLoad<J>(admin ? "/admin/org" : null);
  const [action, setAction] = useState("");
  const audit = useLoad<J[]>(admin ? `/admin/audit?limit=100&action=${encodeURIComponent(action)}` : null);
  const [nu, setNu] = useState(BLANK);
  const [edit, setO] = useState<J | null>(null);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const o = edit ?? org.data;  // unsaved edits, else the stored values
  if (!admin) return <Page title="Administration"><Empty title="Admins only">Ask an organization admin for access.</Empty></Page>;
  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setErr(""); setMsg("");
    try { await fn(); setMsg(ok); users.reload(); org.reload(); audit.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const patch = (u: J, body: J) => run(() => api(`/admin/users/${u.id}`, { method: "PATCH", body }), `Updated ${u.email}`);
  const reset = (u: J) => {
    const password = window.prompt(`New password for ${u.email} (at least 8 characters). Their open sessions will end.`);
    if (password) patch(u, { password });
  };
  const quota = (k: string, label: string) => (
    <Field label={label}><Input type="number" min={0} disabled={o?.quotas_editable === false} value={o?.quotas[k] ?? 0} onChange={(e) => setO({ ...o, quotas: { ...o!.quotas, [k]: Number(e.target.value) } })} /></Field>
  );
  return (
    <Page title="Administration" sub="Users, roles, quotas, retention and the audit log for your organization.">
      <ErrorNote error={err || users.error || org.error || audit.error} />
      {msg && <div className="text-xs text-emerald-400" role="status">{msg}</div>}
      <Card title={`Users${users.data ? ` (${users.data.length === shown ? `first ${shown}` : users.data.length})` : ""}`} action={
        <Input aria-label="Find a user by name or email" placeholder="Find by name or email..." className="w-56" value={find} onChange={(e) => { setFind(e.target.value); setShown(50); }} />}>
        {users.loading && !users.data ? <Spinner /> : (
          <Table empty={<Empty title="No users match" />} head={["User", "Role", "Department", "Status", "Joined", ""]} rows={(users.data || []).map((u) => [
            <div key="u"><div className="text-neutral-200">{u.name}{u.id === user.id ? " (you)" : ""}</div><div className="text-xs text-neutral-500">{u.email}</div></div>,
            <Select key="r" aria-label={`Role for ${u.email}`} className="w-28" value={u.role} onChange={(e) => patch(u, { role: e.target.value })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</Select>,
            <Input key={`d${u.department}`} aria-label={`Department for ${u.email}`} className="w-36" defaultValue={u.department} onBlur={(e) => e.target.value.trim() && e.target.value.trim().toLowerCase() !== u.department && patch(u, { department: e.target.value })} />,
            <button key="a" onClick={() => patch(u, { active: !u.active })} title={u.active ? "Deactivate" : "Reactivate"}><Badge tone={u.active ? "green" : "red"}>{u.active ? "active" : "disabled"}</Badge></button>,
            fmtDate(u.created),
            <Button key="p" small variant="ghost" onClick={() => reset(u)}>Reset password</Button>])} />
        )}
        {users.data?.length === shown && <div className="mt-3"><Button small variant="ghost" onClick={() => setShown(shown + 50)}>Show more</Button></div>}
        <form className="grid md:grid-cols-6 gap-3 items-end mt-4 pt-4 border-t border-neutral-800" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/admin/users", { body: nu }); setFind(nu.email); setShown(50); setNu(BLANK); }, "User created"); }}>
          <div className="md:col-span-2"><Field label="Email"><Input required type="email" autoComplete="off" value={nu.email} onChange={(e) => setNu({ ...nu, email: e.target.value })} /></Field></div>
          <Field label="Name"><Input value={nu.name} onChange={(e) => setNu({ ...nu, name: e.target.value })} /></Field>
          <Field label="Initial password"><Input required type="password" minLength={8} autoComplete="new-password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} /></Field>
          <Field label="Role"><Select value={nu.role} onChange={(e) => setNu({ ...nu, role: e.target.value })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</Select></Field>
          <Field label="Department"><Input value={nu.department} onChange={(e) => setNu({ ...nu, department: e.target.value })} /></Field>
          <div className="md:col-span-6"><Button type="submit"><UserPlus className="w-4 h-4" />Add user</Button></div>
        </form>
        <p className="text-[11px] text-neutral-500 mt-3">Viewers can read and ask. Editors can also upload and manage their own documents. Admins manage everything and can read every document.</p>
      </Card>

      <Card title="Organization, quotas and retention">
        {!o ? <Spinner /> : (
          <form className="grid md:grid-cols-5 gap-4 items-end" onSubmit={(e) => { e.preventDefault(); run(() => api("/admin/org", { method: "PATCH", body: { name: o.name, retention_days: o.retention_days, quotas: o.quotas } }), "Organization updated").then(() => setO(null)); }}>
            <Field label="Organization name"><Input required minLength={2} value={o.name} onChange={(e) => setO({ ...o, name: e.target.value })} /></Field>
            {quota("max_docs", "Max documents")}{quota("max_storage_mb", "Max storage (MB)")}{quota("daily_queries", "Queries per 24h")}
            <Field label="Retention (days)" hint="0 keeps everything"><Input type="number" min={0} max={3650} value={o.retention_days} onChange={(e) => setO({ ...o, retention_days: Number(e.target.value) })} /></Field>
            <div className="md:col-span-5"><Button type="submit">Save</Button>
              {o.retention_days > 0 && <span className="ml-3 text-xs text-amber-400">Documents, conversations and traces older than {o.retention_days} days are permanently deleted by a background job.</span>}
              {o.quotas_editable === false && <span className="ml-3 text-xs text-neutral-500">Quotas are set by the platform operator while open sign-up is enabled.</span>}</div>
          </form>
        )}
      </Card>

      <Card title="Audit log" action={
        <Select aria-label="Filter by action" className="w-44" value={action} onChange={(e) => setAction(e.target.value)}>
          <option value="">All actions</option>{["auth", "document", "user", "apikey", "workspace", "org"].map((a) => <option key={a} value={a}>{a}.*</option>)}</Select>}>
        {audit.loading ? <Spinner /> : (
          <Table head={["When", "User", "Action", "Target", "Details", "IP"]} rows={(audit.data || []).map((a) => [fmtDate(a.created), a.user, <Badge key="a" tone="indigo">{a.action}</Badge>, a.target,
            <span key="d" className="text-xs text-neutral-500 break-all">{Object.keys(a.detail).length ? JSON.stringify(a.detail) : ""}</span>, a.ip])}
            empty={<Empty title="No audit entries match" />} />
        )}
      </Card>
    </Page>
  );
}
