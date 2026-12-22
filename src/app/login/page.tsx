"use client";
import { Lock } from "lucide-react";
import { useState } from "react";
import { Button, ErrorNote, Field, Input } from "@/components/ui";
import { api, J, useLoad } from "@/lib/api";

export default function Login() {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [f, setF] = useState({ org_name: "", name: "", email: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const signup = useLoad<J>("/auth/config").data?.registration_open === true;  // closed once the first organization exists, unless the operator opens it
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "login") {
        const form = new FormData();
        form.append("username", f.email);
        form.append("password", f.password);
        await api("/auth/login", { form });
      } else await api("/auth/register", { body: f });
      window.location.href = "/";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-200 flex items-center justify-center p-4 selection:bg-indigo-500/30">
      <div className="w-full max-w-md bg-neutral-900 border border-neutral-800 rounded-2xl shadow-2xl overflow-hidden">
        <div className="p-8 border-b border-neutral-800">
          <div className="w-12 h-12 bg-indigo-500/10 rounded-xl flex items-center justify-center mb-6"><Lock className="w-6 h-6 text-indigo-400" /></div>
          <h1 className="text-2xl font-semibold mb-2 tracking-tight">{mode === "login" ? "Sign in to LexiScan" : "Create your organization"}</h1>
          <p className="text-sm text-neutral-400">{mode === "login" ? "Access your organization's secured knowledge base." : "You become the admin of a new, isolated organization."}</p>
        </div>
        <form onSubmit={submit} className="p-8 space-y-4">
          {mode === "register" && (
            <>
              <Field label="Organization name"><Input value={f.org_name} onChange={set("org_name")} required minLength={2} autoComplete="organization" /></Field>
              <Field label="Your name"><Input value={f.name} onChange={set("name")} autoComplete="name" /></Field>
            </>
          )}
          <Field label="Email"><Input type="email" value={f.email} onChange={set("email")} required autoComplete="email" /></Field>
          <Field label="Password" hint={mode === "register" ? "At least 8 characters." : undefined}>
            <Input type="password" aria-label="Password" value={f.password} onChange={set("password")} required minLength={mode === "register" ? 8 : 1} autoComplete={mode === "login" ? "current-password" : "new-password"} />
          </Field>
          <ErrorNote error={error} />
          <Button type="submit" busy={busy} className="w-full py-2.5">{mode === "login" ? "Sign in" : "Create organization"}</Button>
          {(signup || mode === "register") && (
            <button type="button" onClick={() => { setMode(mode === "login" ? "register" : "login"); setError(""); }} className="w-full text-xs text-neutral-500 hover:text-indigo-400">
              {mode === "login" ? "New here? Create an organization" : "Already have an account? Sign in"}
            </button>
          )}
        </form>
      </div>
    </div>
  );
}
