"use client";
import { AlertTriangle, CheckCircle2, ExternalLink, FileText, ShieldQuestion, ThumbsDown, ThumbsUp, Wrench } from "lucide-react";
import Link from "next/link";
import React, { useCallback, useRef, useState } from "react";
import { api, atSeconds, J, stream } from "@/lib/api";
import { Badge, cx } from "./ui";

export type Turn = { role: "user" | "assistant"; content: string; meta?: J; status?: string; plan?: string[]; conflicts?: J[]; tools?: J[]; error?: string };

/** Drives one streamed request (chat / research / agent / compare) and folds its NDJSON events into a Turn. */
export function useStream() {
  const [busy, setBusy] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const run = useCallback(async (path: string, body: J, update: (fn: (t: Turn) => Turn) => void, onSession?: (id: string) => void) => {
    setBusy(true);
    abort.current = new AbortController();
    try {
      await stream(path, body, (e) => {
        if (e.type === "session") onSession?.(e.session_id);
        else if (e.type === "status") update((t) => ({ ...t, status: e.stage }));
        else if (e.type === "plan") update((t) => ({ ...t, plan: e.questions }));
        else if (e.type === "conflicts") update((t) => ({ ...t, conflicts: e.conflicts }));
        else if (e.type === "tool") update((t) => ({ ...t, tools: [...(t.tools || []), e] }));
        else if (e.type === "sources") update((t) => ({ ...t, meta: { ...t.meta, sources: e.sources, images: e.images, query: e.query, query_class: e.query_class } }));
        else if (e.type === "content") update((t) => ({ ...t, content: t.content + e.content }));
        else if (e.type === "final") update((t) => ({ ...t, status: undefined, meta: { ...t.meta, ...e } }));
        else if (e.type === "error") update((t) => ({ ...t, status: undefined, error: e.content }));
      }, abort.current.signal);
    } catch (err) {
      if ((err as Error).name !== "AbortError") update((t) => ({ ...t, status: undefined, error: (err as Error).message }));
    } finally {
      update((t) => ({ ...t, status: undefined }));
      setBusy(false);
    }
  }, []);
  return { busy, run, stop: () => abort.current?.abort() };
}

/** Minimal Markdown (headings, bullets, bold, code) with [n] citations rendered as buttons. */
function Rich({ text, onCite, max }: { text: string; onCite: (n: number) => void; max: number }) {
  const inline = (s: string, key: number) =>
    s.split(/(\[\d+\]|\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) => {
      const c = part.match(/^\[(\d+)\]$/);
      if (c && Number(c[1]) >= 1 && Number(c[1]) <= max)
        return <button key={`${key}-${i}`} onClick={() => onCite(Number(c[1]))} title={`Show source ${c[1]}`}
          className="inline-flex items-center justify-center min-w-5 h-5 px-1 mx-0.5 rounded bg-indigo-500/15 text-indigo-300 text-[11px] font-semibold align-baseline hover:bg-indigo-500/30">{c[1]}</button>;
      if (part.startsWith("**")) return <strong key={`${key}-${i}`} className="text-neutral-100">{part.slice(2, -2)}</strong>;
      if (part.startsWith("`")) return <code key={`${key}-${i}`} className="px-1 rounded bg-neutral-800 text-[13px]">{part.slice(1, -1)}</code>;
      return <React.Fragment key={`${key}-${i}`}>{part}</React.Fragment>;
    });
  return (
    <div className="space-y-2 leading-relaxed">
      {text.split("\n").map((line, i) => {
        const h = line.match(/^(#{1,4})\s+(.*)/);
        if (h) return <h3 key={i} className="text-sm font-semibold text-neutral-100 pt-2">{inline(h[2], i)}</h3>;
        const b = line.match(/^\s*[-*]\s+(.*)/);
        if (b) return <div key={i} className="flex gap-2 pl-1"><span className="text-neutral-600">•</span><span>{inline(b[1], i)}</span></div>;
        return line.trim() ? <p key={i}>{inline(line, i)}</p> : null;
      })}
    </div>
  );
}

function SourceCard({ s, open, onToggle }: { s: J; open: boolean; onToggle: () => void }) {
  const hasImage = /\.(pdf|png|jpe?g|webp)$/i.test(s.filename) && s.page > 0;
  return (
    <div id={`src-${s.n}`} className={cx("rounded-lg border text-xs transition-colors", open ? "border-indigo-500/50 bg-indigo-500/5" : "border-neutral-800 bg-neutral-950/50")}>
      <button onClick={onToggle} className="w-full flex items-center gap-2 px-3 py-2 text-left" aria-expanded={open}>
        <span className="w-5 h-5 rounded bg-indigo-500/15 text-indigo-300 font-semibold grid place-items-center shrink-0">{s.n}</span>
        <FileText className="w-3.5 h-3.5 text-neutral-500 shrink-0" />
        <span className="truncate text-neutral-200">{s.filename}</span>
        {s.page > 0 && <span className="text-neutral-500 shrink-0">p.{s.page}</span>}
        {s.kind !== "text" && <Badge>{s.kind}</Badge>}
        {s.stale && <Badge tone="amber"><AlertTriangle className="w-3 h-3" />{s.stale === "sync_failed" ? "Last sync with its source failed" : "Sync with its source is overdue"}{s.checked ? `: copy of ${new Date(s.checked).toLocaleDateString()}` : ""}</Badge>}
        {typeof s.score === "number" && <span className="ml-auto tabular-nums text-neutral-500 shrink-0">{s.score.toFixed(3)}</span>}
      </button>
      {open && (
        <div className="px-3 pb-3 space-y-2">
          {s.section && <div className="text-neutral-500">{atSeconds(s.section) === null ? `Section: ${s.section}` : `Said ${s.section}`}</div>}
          <pre tabIndex={0} className="whitespace-pre-wrap font-sans text-neutral-300 bg-neutral-950 border border-neutral-800 rounded p-2 max-h-56 overflow-y-auto custom-scrollbar">{s.text}</pre>
          {hasImage && (
            // eslint-disable-next-line @next/next/no-img-element
            <img src={`/api/v1/documents/${s.doc_id}/pages/${s.page}`} alt={`${s.filename} page ${s.page}`} loading="lazy" className="w-full rounded border border-neutral-800 bg-white" />
          )}
          <Link href={`/documents/${s.doc_id}${s.page ? `?page=${s.page}` : atSeconds(s.section) !== null ? `?t=${atSeconds(s.section)}` : ""}`} className="inline-flex items-center gap-1 text-indigo-400 hover:underline">
            Open in document inspector <ExternalLink className="w-3 h-3" />
          </Link>
        </div>
      )}
    </div>
  );
}

/** Pictures found by what they show (image search). Each opens its document; the score is the picture-to-question similarity. */
export function Pictures({ images }: { images?: J[] }) {
  if (!images?.length) return null;
  return (
    <div className="space-y-1.5">
      <div className="text-[11px] uppercase tracking-wider text-neutral-500">Related pictures ({images.length})</div>
      <ul className="grid grid-cols-2 sm:grid-cols-4 gap-2">
        {images.map((im) => (
          <li key={im.chunk_id}>
            <a href={`/documents/${im.doc_id}`} className="block border border-neutral-800 rounded-lg overflow-hidden hover:border-indigo-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-400">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={`/api/v1/documents/${im.doc_id}/pages/${im.page || 1}`} alt={im.text || `Picture from ${im.filename}`} loading="lazy" className="w-full h-28 object-cover bg-white" />
              <div className="px-2 py-1 text-[11px] text-neutral-400 truncate">{im.filename}{im.page ? ` · p.${im.page}` : ""} · {im.score?.toFixed(2)}</div>
            </a>
          </li>
        ))}
      </ul>
    </div>
  );
}

const VERDICT: Record<string, [string, "green" | "amber" | "red"]> = { supported: ["Supported", "green"], unverified: ["Not confirmed", "amber"], contradicted: ["Contradicted", "red"] };

/** Every claim of the answer with what the entailment check found: its verdict, how sure, and the passage that decided it. */
function ClaimCheck({ ver, onCite }: { ver: J; onCite: (n: number) => void }) {
  const claims: J[] = (ver.sentences || []).filter((s: J) => s.verdict);
  if (!claims.length) return null;
  const bad = claims.filter((c) => c.verdict !== "supported").length;
  const src = (n: number) => <button onClick={() => onCite(n)} className="text-indigo-400 hover:underline">[{n}]</button>;
  return (
    <details open={bad > 0} className="text-xs bg-neutral-950/60 border border-neutral-800 rounded-lg p-3">
      <summary className="cursor-pointer text-neutral-400">Claim check: {claims.length - bad} of {claims.length} claims supported by the sources</summary>
      <ul className="mt-2 space-y-2">
        {claims.map((c, i) => (
          <li key={i} className="space-y-0.5">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={VERDICT[c.verdict][1]}>{VERDICT[c.verdict][0]}</Badge>
              <span className="text-neutral-500">{Math.round(c.support * 100)}% support{c.verdict === "supported" && c.source ? <> in {src(c.source)}</> : null}</span>
            </div>
            <div className="text-neutral-300">{c.text}</div>
            {c.verdict === "supported" && c.quote && <div className="text-neutral-500 border-l border-neutral-700 pl-2">{c.quote}</div>}
            {c.verdict === "supported" && c.at != null && c.at_doc != null && (
              <Link href={`/documents/${c.at_doc}?t=${c.at}`} className="text-indigo-400 hover:underline">
                Said at {Math.floor(c.at / 3600)}:{String(Math.floor(c.at / 60) % 60).padStart(2, "0")}:{String(c.at % 60).padStart(2, "0")}: listen from there
              </Link>
            )}
            {c.against && <div className="text-red-300/90 border-l border-red-500/40 pl-2">Source {src(c.against)} says: {c.against_quote}</div>}
            {c.elsewhere && <div className="text-amber-200/90 border-l border-amber-500/40 pl-2">Not in the source it cites, but source {src(c.elsewhere)} says: {c.elsewhere_quote}</div>}
            {c.verdict === "unverified" && !c.elsewhere && !c.against && <div className="text-neutral-500">No retrieved passage states this{c.cites?.length ? "" : "; it also cites no source"}.</div>}
          </li>
        ))}
      </ul>
    </details>
  );
}

export function Answer({ turn }: { turn: Turn }) {
  const [open, setOpen] = useState<number | null>(null);
  const [rating, setRating] = useState(0);
  const m = turn.meta || {};
  const sources: J[] = m.sources || [];
  const ver = m.verification;
  const cite = (n: number) => {
    setOpen(n);
    setTimeout(() => document.getElementById(`src-${n}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 30);
  };
  const rate = async (r: number) => {
    setRating(r);
    await api("/chat/feedback", { body: { trace_id: m.trace_id, rating: r } }).catch(() => setRating(0));
  };
  return (
    <div className="space-y-3 text-[14.5px] text-neutral-300">
      {turn.plan && (
        <div className="text-xs bg-neutral-950/60 border border-neutral-800 rounded-lg p-3">
          <div className="text-neutral-500 mb-1">Research plan</div>
          <ol className="list-decimal pl-4 space-y-0.5 text-neutral-300">{turn.plan.map((q) => <li key={q}>{q}</li>)}</ol>
        </div>
      )}
      {(turn.conflicts ?? turn.meta?.conflicts)?.length > 0 && (
        <div className="text-xs bg-amber-500/5 border border-amber-500/30 rounded-lg p-3" role="note" aria-label="Sources that disagree">
          <div className="text-amber-300 mb-1">Sources that disagree</div>
          <ul className="space-y-1 text-neutral-300">
            {(turn.conflicts ?? turn.meta?.conflicts).map((c: J, i: number) => (
              <li key={i}><span className="text-neutral-400">{c.topic}:</span> [{c.a}] {c.a_file} says <q>{c.a_value}</q>; [{c.b}] {c.b_file} says <q>{c.b_value}</q></li>
            ))}
          </ul>
        </div>
      )}
      {turn.tools?.map((t, i) => (
        <div key={i} className="text-xs bg-neutral-950/60 border border-neutral-800 rounded-lg p-3 font-mono">
          <div className="flex items-center gap-2 text-amber-400 font-sans"><Wrench className="w-3.5 h-3.5" />Tool: {t.tool}</div>
          <div className="text-neutral-400 mt-1 break-all">{JSON.stringify(t.input)}</div>
          <div className="text-neutral-500 mt-1 whitespace-pre-wrap break-all max-h-32 overflow-y-auto custom-scrollbar">{t.output}</div>
        </div>
      ))}
      {turn.content && <Rich text={turn.content} onCite={cite} max={sources.length} />}
      {/* said by a screen reader: what is happening, then that the answer has arrived (the text itself streams in silently) */}
      <div role="status" className="sr-only">{turn.status ? `${turn.status}…` : turn.error ? "" : m.trace_id ? "Answer ready" : ""}</div>
      {turn.status && <div aria-hidden className="flex items-center gap-2 text-xs text-neutral-500"><span className="w-1.5 h-1.5 rounded-full bg-indigo-400 animate-pulse" />{turn.status}...</div>}
      {turn.error && <div role="alert" className="text-sm text-red-300 bg-red-500/10 border border-red-500/20 rounded-lg px-3 py-2">{turn.error}</div>}

      {m.trace_id && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          {m.below_cut != null && <Badge tone="red"><AlertTriangle className="w-3 h-3" />Below this workspace&apos;s reliability cut ({Math.round(m.below_cut * 100)}%): check it before relying on it</Badge>}
          {m.degraded && <Badge tone="amber"><AlertTriangle className="w-3 h-3" />Language model unreachable: passages quoted as found</Badge>}
          {m.abstained ? <Badge tone="amber"><ShieldQuestion className="w-3 h-3" />Abstained: insufficient evidence</Badge>
            : <Badge tone={m.confidence >= 0.6 ? "green" : m.confidence >= 0.3 ? "amber" : "red"}>Confidence {(m.confidence * 100).toFixed(0)}%</Badge>}
          {ver?.citation_correctness != null && (
            <Badge tone={ver.citation_correctness === 1 ? "green" : "amber"}>
              {ver.citation_correctness === 1 ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
              {Math.round(ver.citation_correctness * ver.cited_sentences)}/{ver.cited_sentences} cited claims verified
            </Badge>
          )}
          {ver?.contradicted?.length > 0 && <Badge tone="red"><AlertTriangle className="w-3 h-3" />{ver.contradicted.length} claim{ver.contradicted.length > 1 ? "s" : ""} contradicted by a source</Badge>}
          {!m.abstained && ver?.uncited?.length > 0 && <Badge tone="amber">{ver.uncited.length} uncited claim{ver.uncited.length > 1 ? "s" : ""}</Badge>}
          <Link href={`/traces?id=${m.trace_id}`} className="text-[11px] text-neutral-500 hover:text-indigo-400">trace</Link>
          <span className="ml-auto flex gap-1">
            <button aria-label="Helpful" onClick={() => rate(1)} className={cx("p-1.5 rounded hover:bg-neutral-800", rating === 1 ? "text-emerald-400" : "text-neutral-500")}><ThumbsUp className="w-3.5 h-3.5" /></button>
            <button aria-label="Not helpful" onClick={() => rate(-1)} className={cx("p-1.5 rounded hover:bg-neutral-800", rating === -1 ? "text-red-400" : "text-neutral-500")}><ThumbsDown className="w-3.5 h-3.5" /></button>
          </span>
        </div>
      )}
      {ver?.method === "entailment" ? <ClaimCheck ver={ver} onCite={cite} /> : ver?.unsupported?.length > 0 && (
        <div className="text-xs bg-amber-500/5 border border-amber-500/20 rounded-lg p-3 text-amber-200/90">
          <div className="font-medium mb-1">Claims not found in their cited source:</div>
          <ul className="list-disc pl-4 space-y-0.5">{ver.unsupported.map((u: string) => <li key={u}>{u}</li>)}</ul>
        </div>
      )}
      <Pictures images={m.images} />
      {sources.length > 0 && (
        <div className="space-y-1.5">
          <div className="text-[11px] uppercase tracking-wider text-neutral-500">Sources ({sources.length})</div>
          {sources.map((s) => <SourceCard key={s.n} s={s} open={open === s.n} onToggle={() => setOpen(open === s.n ? null : s.n)} />)}
        </div>
      )}
    </div>
  );
}
