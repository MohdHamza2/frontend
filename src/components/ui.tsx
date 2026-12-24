"use client";
import { clsx } from "clsx";
import { AlertTriangle, Inbox, Loader2 } from "lucide-react";
import React from "react";

export const cx = clsx;

export function Card({ title, action, children, className }: { title?: React.ReactNode; action?: React.ReactNode; children: React.ReactNode; className?: string }) {
  return (
    <section className={cx("bg-neutral-900 border border-neutral-800 rounded-xl", className)}>
      {(title || action) && (
        <header className="flex items-center justify-between gap-3 px-5 py-3.5 border-b border-neutral-800">
          <h2 className="text-sm font-semibold text-neutral-100">{title}</h2>
          {action}
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  );
}

type BtnProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "ghost" | "danger"; busy?: boolean; small?: boolean };
export function Button({ variant = "primary", busy, small, className, children, disabled, ...p }: BtnProps) {
  const v = { primary: "bg-indigo-500 hover:bg-indigo-600 text-white", ghost: "bg-neutral-800 hover:bg-neutral-700 text-neutral-200 border border-neutral-700",
              danger: "bg-red-500/10 hover:bg-red-500/20 text-red-400 border border-red-500/30" }[variant];
  return (
    <button {...p} disabled={disabled || busy}
      className={cx("inline-flex items-center justify-center gap-2 rounded-lg font-medium transition-colors disabled:opacity-50 disabled:cursor-not-allowed focus-visible:outline-2 focus-visible:outline-indigo-400",
        small ? "px-2.5 py-1.5 text-xs" : "px-4 py-2 text-sm", v, className)}>
      {busy && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
      {children}
    </button>
  );
}

const field = "w-full bg-neutral-950 border border-neutral-800 rounded-lg px-3 py-2 text-sm text-neutral-200 placeholder:text-neutral-600 focus:outline-none focus:ring-2 focus:ring-indigo-500/50 focus:border-indigo-500";
export const Input = (p: React.InputHTMLAttributes<HTMLInputElement>) => <input {...p} className={cx(field, p.className)} />;
export const Textarea = (p: React.TextareaHTMLAttributes<HTMLTextAreaElement>) => <textarea {...p} className={cx(field, "font-mono text-xs", p.className)} />;
export const Select = (p: React.SelectHTMLAttributes<HTMLSelectElement>) => <select {...p} className={cx(field, p.className)} />;

export function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="block text-xs font-medium text-neutral-400 mb-1.5">{label}</span>
      {children}
      {hint && <span className="block text-[11px] text-neutral-500 mt-1">{hint}</span>}
    </label>
  );
}

export function Toggle({ label, hint, checked, onChange, disabled }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className={cx("flex items-start gap-3 cursor-pointer", disabled && "opacity-50 cursor-not-allowed")}>
      <input type="checkbox" className="mt-0.5 accent-indigo-500 w-4 h-4" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>
        <span className="block text-sm text-neutral-200">{label}</span>
        {hint && <span className="block text-[11px] text-neutral-500">{hint}</span>}
      </span>
    </label>
  );
}

const tones: Record<string, string> = {
  green: "bg-emerald-500/10 text-emerald-400 border-emerald-500/20", red: "bg-red-500/10 text-red-400 border-red-500/20",
  amber: "bg-amber-500/10 text-amber-400 border-amber-500/20", indigo: "bg-indigo-500/10 text-indigo-300 border-indigo-500/20",
  gray: "bg-neutral-800 text-neutral-400 border-neutral-700",
};
export const Badge = ({ tone = "gray", children }: { tone?: string; children: React.ReactNode }) => (
  <span className={cx("inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium border whitespace-nowrap", tones[tone] || tones.gray)}>{children}</span>
);
export const statusTone = (s: string) => ({ ready: "green", done: "green", ok: "green", failed: "red", error: "red", processing: "amber", running: "amber", queued: "amber" }[s] || "gray");

export function Stat({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="bg-neutral-900 border border-neutral-800 rounded-xl p-4">
      <div className="text-xs text-neutral-500">{label}</div>
      <div className="text-2xl font-semibold text-neutral-100 mt-1 tabular-nums">{value}</div>
      {sub && <div className="text-[11px] text-neutral-500 mt-1">{sub}</div>}
    </div>
  );
}

export const Spinner = ({ label = "Loading..." }: { label?: string }) => (
  <div className="flex items-center gap-2 text-sm text-neutral-500 py-8 justify-center"><Loader2 className="w-4 h-4 animate-spin" />{label}</div>
);

export const Empty = ({ title, children }: { title: string; children?: React.ReactNode }) => (
  <div className="text-center py-10 px-4">
    <Inbox className="w-8 h-8 text-neutral-700 mx-auto mb-3" />
    <div className="text-sm text-neutral-300">{title}</div>
    {children && <div className="text-xs text-neutral-500 mt-1.5 max-w-md mx-auto">{children}</div>}
  </div>
);

export const ErrorNote = ({ error, retry }: { error?: string; retry?: () => void }) =>
  error ? (
    <div role="alert" className="flex items-start gap-2 text-sm bg-red-500/10 border border-red-500/20 text-red-300 rounded-lg px-3 py-2.5">
      <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
      <span className="flex-1">{error}</span>
      {retry && <button onClick={retry} className="underline text-xs shrink-0">Retry</button>}
    </div>
  ) : null;

export const Page = ({ title, sub, action, children }: { title: string; sub?: string; action?: React.ReactNode; children: React.ReactNode }) => (
  <div className="max-w-7xl mx-auto p-6 lg:p-8 space-y-6">
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-neutral-100">{title}</h1>
        {sub && <p className="text-sm text-neutral-500 mt-1">{sub}</p>}
      </div>
      {action}
    </div>
    {children}
  </div>
);

export function Table({ head, rows, empty }: { head: React.ReactNode[]; rows: React.ReactNode[][]; empty?: React.ReactNode }) {
  if (!rows.length) return <>{empty}</>;
  return (
    <div className="overflow-x-auto -mx-5">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-[11px] uppercase tracking-wider text-neutral-500 border-b border-neutral-800">
            {head.map((h, i) => <th key={i} className="font-medium px-5 py-2 whitespace-nowrap">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-neutral-800/60 last:border-0 hover:bg-neutral-800/30">
              {r.map((c, j) => <td key={j} className="px-5 py-2.5 align-top text-neutral-300">{c}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Horizontal bar list: [{label, value}] scaled to the largest value. */
export function Bars({ data, fmt = (n) => String(n) }: { data: { label: string; value: number }[]; fmt?: (n: number) => string }) {
  const max = Math.max(1, ...data.map((d) => d.value));
  return (
    <div className="space-y-2">
      {data.map((d) => (
        <div key={d.label} className="flex items-center gap-3 text-xs">
          <span className="w-28 shrink-0 truncate text-neutral-400" title={d.label}>{d.label}</span>
          <div className="flex-1 h-2 rounded bg-neutral-800 overflow-hidden"><div className="h-full bg-indigo-500 rounded" style={{ width: `${(d.value / max) * 100}%` }} /></div>
          <span className="w-16 text-right tabular-nums text-neutral-300">{fmt(d.value)}</span>
        </div>
      ))}
    </div>
  );
}

export const Progress = ({ value, label = "Progress" }: { value: number; label?: string }) => (
  <div className="h-1.5 rounded bg-neutral-800 overflow-hidden" role="progressbar" aria-label={label} aria-valuenow={Math.round(value * 100)} aria-valuemin={0} aria-valuemax={100}>
    <div className="h-full bg-indigo-500 transition-all" style={{ width: `${Math.min(100, value * 100)}%` }} />
  </div>
);
