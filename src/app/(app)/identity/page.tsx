"use client";
import { Copy, KeyRound, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Badge, Button, Card, Empty, ErrorNote, Field, Input, Page, Select, Spinner, Table, Textarea, Toggle } from "@/components/ui";
import { api, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

const BLANK = { kind: "oidc", label: "", issuer: "", client_id: "", client_secret: "", sso_url: "", certificate: "", domains: "", default_role: "viewer", email_claim: "email", group_claim: "",
  auto_provision: true, require_verified_email: true };

// what the server stores -> what the form edits, and back
const toForm = (p: J) => ({ ...BLANK, ...p, client_secret: "", domains: (p.allowed_domains || []).join(", ") });
const toBody = (f: J) => ({ kind: f.kind, label: f.label, issuer: f.issuer, client_id: f.client_id, client_secret: f.client_secret, sso_url: f.sso_url, certificate: f.certificate,
  allowed_domains: String(f.domains).split(",").map((d) => d.trim()).filter(Boolean), default_role: f.default_role, email_claim: f.email_claim || "email", group_claim: f.group_claim,
  auto_provision: f.auto_provision, require_verified_email: f.require_verified_email, enabled: f.enabled ?? true });

const Address = ({ label, value }: { label: string; value: string }) => (
  <div className="text-[11px] text-neutral-400 break-all"><span className="text-neutral-500">{label}: </span><code>{value}</code></div>
);

export default function Identity() {
  const { user } = useApp();
  const admin = user.scopes.includes("admin");
  const { data, error, loading, reload } = useLoad<J>(admin ? "/admin/identity" : null);
  const [f, setF] = useState<J>(BLANK);
  const [editing, setEditing] = useState<number | null>(null);
  const [rows, setRows] = useState<J[] | null>(null);  // unsaved edits of the group mapping, else the stored one
  const [token, setToken] = useState("");
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");
  if (!admin) return <Page title="Identity"><Empty title="Admins only">Sign-on providers and provisioning are set up by an organization admin.</Empty></Page>;
  const guard = async (fn: () => Promise<unknown>, ok: string) => { setErr(""); setNote(""); try { await fn(); setNote(ok); reload(); } catch (e) { setErr((e as Error).message); } };
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => setF({ ...f, [k]: e.target.value });
  const stored: J[] = data ? [...new Set([...Object.keys(data.group_roles), ...Object.keys(data.group_departments)])].map((g) => ({ group: g, role: data.group_roles[g] || "", department: data.group_departments[g] || "" })) : [];
  const mapping = rows ?? stored;
  const row = (i: number, k: string, v: string) => setRows(mapping.map((r, j) => (j === i ? { ...r, [k]: v } : r)));
  const saveMapping = () => guard(async () => {
    const named = mapping.filter((r) => r.group.trim());
    await api("/admin/identity/groups", { method: "PUT", body: {
      group_roles: Object.fromEntries(named.filter((r) => r.role).map((r) => [r.group.trim(), r.role])),
      group_departments: Object.fromEntries(named.filter((r) => r.department.trim()).map((r) => [r.group.trim(), r.department.trim()])) } });
    setRows(null);
  }, "Group mapping saved and applied to everyone who has groups.");
  const saml = f.kind === "saml";

  return (
    <Page title="Identity" sub="How people sign in and what their groups give them: sign-on providers (OpenID Connect or SAML 2.0), group mapping, and provisioning from your directory (SCIM 2.0).">
      <ErrorNote error={err || error} retry={error ? reload : undefined} />
      {note && <div role="status" className="text-sm text-emerald-300 border border-emerald-500/30 bg-emerald-500/5 rounded-lg px-3 py-2">{note}</div>}
      {data && !data.public_url && <div role="status" className="text-sm text-amber-300 border border-amber-500/30 bg-amber-500/5 rounded-lg px-3 py-2">Set PUBLIC_URL on the server (the address people open) before adding a provider: the provider sends people back to it.</div>}

      <Card title="Sign-on providers">
        {loading ? <Spinner /> : (
          <Table head={["Name", "Kind", "Status", "Addresses to register at the provider", ""]} rows={(data?.providers || []).map((p: J) => [
            p.label, p.kind === "saml" ? "SAML 2.0" : "OpenID Connect",
            <Badge key="s" tone={p.enabled ? "green" : "gray"}>{p.enabled ? "on" : "off"}</Badge>,
            <div key="a" className="space-y-0.5 max-w-md">
              {p.kind === "saml" ? <><Address label="Reply (ACS) URL" value={p.acs} /><Address label="Entity ID / metadata" value={p.metadata} /></> : <Address label="Redirect URI" value={p.redirect_uri} />}
              <Address label="Start link for people" value={p.start} />
            </div>,
            <div key="x" className="flex gap-2 justify-end">
              <Button small variant="ghost" onClick={() => { setEditing(p.id); setF(toForm(p)); }}>Edit</Button>
              <Button small variant="ghost" onClick={() => guard(() => api(`/admin/identity/providers/${p.id}`, { method: "PUT", body: { ...toBody(toForm(p)), enabled: !p.enabled } }), p.enabled ? "Provider switched off" : "Provider switched on")}>{p.enabled ? "Switch off" : "Switch on"}</Button>
              <Button small variant="danger" aria-label={`Delete ${p.label}`} onClick={() => window.confirm(`Delete ${p.label}? People who sign in with it will need another way in.`) && guard(() => api(`/admin/identity/providers/${p.id}`, { method: "DELETE" }), "Provider deleted")}><Trash2 className="w-3.5 h-3.5" /></Button>
            </div>,
          ])} empty={<Empty title="No providers yet">Add one below. People keep signing in with a password until you do.</Empty>} />
        )}
      </Card>

      <Card title={editing ? `Edit ${f.label}` : "Add a provider"}>
        <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); guard(async () => {
          await api(editing ? `/admin/identity/providers/${editing}` : "/admin/identity/providers", { method: editing ? "PUT" : "POST", body: toBody(f) });
          setEditing(null); setF(BLANK);
        }, editing ? "Provider saved" : "Provider added. Register the addresses shown in the list at the provider."); }}>
          <div className="grid md:grid-cols-3 gap-4">
            <Field label="Kind"><Select value={f.kind} disabled={!!editing} onChange={set("kind")}><option value="oidc">OpenID Connect (Entra ID, Google, Okta, Keycloak)</option><option value="saml">SAML 2.0</option></Select></Field>
            <Field label="Name on the sign-in button"><Input required maxLength={100} value={f.label} onChange={set("label")} placeholder="e.g. Company login" /></Field>
            <Field label={saml ? "Provider's entity ID" : "Issuer"} hint={saml ? undefined : "e.g. https://login.microsoftonline.com/<tenant>/v2.0"}><Input required value={f.issuer} onChange={set("issuer")} /></Field>
          </div>
          {saml ? (
            <div className="grid md:grid-cols-2 gap-4">
              <Field label="Provider's sign-in address (HTTP-Redirect)"><Input required type="url" value={f.sso_url} onChange={set("sso_url")} /></Field>
              <Field label="Provider's signing certificate (PEM)"><Textarea required rows={4} value={f.certificate} onChange={set("certificate")} placeholder="-----BEGIN CERTIFICATE-----" /></Field>
            </div>
          ) : (
            <div className="grid md:grid-cols-2 gap-4">
              <Field label="Client ID"><Input required value={f.client_id} onChange={set("client_id")} autoComplete="off" /></Field>
              <Field label="Client secret" hint={editing ? "Leave empty to keep the stored one." : "Stored encrypted. Leave empty for a public client (PKCE only)."}><Input type="password" autoComplete="new-password" value={f.client_secret} onChange={set("client_secret")} /></Field>
            </div>
          )}
          <div className="grid md:grid-cols-4 gap-4">
            <Field label="Email domains that may sign in" hint="Comma-separated. New accounts are only created for these."><Input value={f.domains} onChange={set("domains")} placeholder="example.com" /></Field>
            <Field label="Role of a new account"><Select value={f.default_role} onChange={set("default_role")}><option value="viewer">viewer</option><option value="editor">editor</option></Select></Field>
            <Field label={saml ? "Email attribute" : "Email claim"} hint={saml ? "Default: the NameID." : "Entra ID: preferred_username"}><Input value={f.email_claim} onChange={set("email_claim")} /></Field>
            <Field label={saml ? "Groups attribute" : "Groups claim"} hint="Empty: groups are not read at sign-in."><Input value={f.group_claim} onChange={set("group_claim")} placeholder="groups" /></Field>
          </div>
          <div className="grid md:grid-cols-2 gap-4">
            <Toggle label="Create an account at a person's first sign-in" hint="Only for the email domains above." checked={f.auto_provision} onChange={(v) => setF({ ...f, auto_provision: v })} />
            {!saml && <Toggle label="Require a verified email address" hint="Switch off for Entra ID, which does not send that claim." checked={f.require_verified_email} onChange={(v) => setF({ ...f, require_verified_email: v })} />}
          </div>
          <div className="flex gap-2">
            <Button type="submit"><Plus className="w-4 h-4" />{editing ? "Save provider" : "Add provider"}</Button>
            {editing && <Button type="button" variant="ghost" onClick={() => { setEditing(null); setF(BLANK); }}>Cancel</Button>}
          </div>
          <p className="text-[11px] text-neutral-500">Whoever runs the provider can sign in as any person of this organization whose address it states, and with a group mapping can make them an admin. Add only a provider you trust.</p>
        </form>
      </Card>

      <Card title="What groups give" action={<Button small variant="ghost" onClick={() => setRows([...mapping, { group: "", role: "", department: "" }])}><Plus className="w-3.5 h-3.5" />Add group</Button>}>
        <p className="text-xs text-neutral-400 mb-3">Groups come from a provider&apos;s groups claim or from your directory (SCIM). Once any group has a role here, the directory decides roles: a person gets the highest role of their groups, or viewer when none is listed. The same goes for departments. Documents can also be restricted to a group by name.</p>
        {mapping.length === 0 ? <Empty title="No groups mapped">Roles and departments stay as admins set them.</Empty> : (
          <div className="space-y-2">
            {mapping.map((r, i) => (
              <div key={i} className="grid grid-cols-[1fr_10rem_1fr_auto] gap-2 items-center">
                <Input aria-label="Group name" placeholder="Group name" value={r.group} onChange={(e) => row(i, "group", e.target.value)} />
                <Select aria-label={`Role for ${r.group || "this group"}`} value={r.role} onChange={(e) => row(i, "role", e.target.value)}><option value="">no role</option><option>viewer</option><option>editor</option><option>admin</option></Select>
                <Input aria-label={`Department for ${r.group || "this group"}`} placeholder="Department (optional)" value={r.department} onChange={(e) => row(i, "department", e.target.value)} />
                <Button small variant="ghost" aria-label={`Remove ${r.group || "this row"}`} onClick={() => setRows(mapping.filter((_, j) => j !== i))}><Trash2 className="w-3.5 h-3.5" /></Button>
              </div>
            ))}
          </div>
        )}
        {rows && <div className="mt-3 flex gap-2"><Button onClick={saveMapping}>Save mapping</Button><Button variant="ghost" onClick={() => setRows(null)}>Discard</Button></div>}
      </Card>

      <Card title="Provisioning from your directory (SCIM 2.0)">
        <p className="text-xs text-neutral-400 mb-3">Your directory (Entra ID, Okta and others) creates, updates and removes accounts and groups here. Removing or deactivating a person ends their sessions and API keys at once.</p>
        {data && <Address label="Tenant URL" value={data.scim.base_url} />}
        <div className="mt-3 flex items-center gap-3">
          <Badge tone={data?.scim.enabled ? "green" : "gray"}>{data?.scim.enabled ? "on" : "off"}</Badge>
          <Button small onClick={() => (!data?.scim.enabled || window.confirm("Create a new token? The current one stops working at once.")) && guard(async () => setToken((await api("/admin/identity/scim-token", { method: "POST" })).token), "Token created. Copy it now: it is not shown again.")}><KeyRound className="w-3.5 h-3.5" />{data?.scim.enabled ? "Replace token" : "Create token"}</Button>
          {data?.scim.enabled && <Button small variant="danger" onClick={() => window.confirm("Switch provisioning off? Your directory can no longer change accounts here.") && guard(async () => { await api("/admin/identity/scim-token", { method: "DELETE" }); setToken(""); }, "Provisioning switched off")}>Switch off</Button>}
        </div>
        {token && (
          <div className="mt-3 flex items-center gap-2">
            <code className="text-xs break-all bg-neutral-950 border border-neutral-800 rounded px-2 py-1.5" data-testid="scim-token">{token}</code>
            <Button small variant="ghost" aria-label="Copy token" onClick={() => navigator.clipboard.writeText(token)}><Copy className="w-3.5 h-3.5" /></Button>
          </div>
        )}
      </Card>
    </Page>
  );
}
