"use client";
import { Download, Plus, Send, Square, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Answer, Turn, useStream } from "@/components/Answer";
import { Button, cx, Empty, ErrorNote, Input, Page, Select } from "@/components/ui";
import { api, J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

export default function Chat() {
  const { ws } = useApp();
  const sessions = useLoad<J[]>("/chat/sessions");
  const docs = useLoad<J[]>(`/documents?workspace_id=${ws.id}`);
  const [sid, setSid] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("chat");
  const [docId, setDocId] = useState("");
  const [asOf, setAsOf] = useState("");  // a date: answer from the document versions that stood then
  const [err, setErr] = useState("");
  const { busy, run, stop } = useStream();
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); }, [turns]);

  const open = async (id: string) => {
    setErr("");
    try {
      const s = await api(`/chat/sessions/${id}`);
      setSid(id);
      setTurns(s.messages);
    } catch (e) { setErr((e as Error).message); }
  };
  const remove = async (id: string) => {
    if (!window.confirm("Delete this conversation?")) return;
    try {
      await api(`/chat/sessions/${id}`, { method: "DELETE" });
      if (id === sid) { setSid(null); setTurns([]); }
      sessions.reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    const query = q.trim();
    if (!query || busy) return;
    setQ("");
    const when = mode === "chat" ? asOf : "";
    setTurns((t) => [...t, { role: "user", content: when ? `${query} (as the documents stood on ${when})` : query }, { role: "assistant", content: "", status: "starting" }]);
    await run("/chat/ask", { query, session_id: sid, workspace_id: ws.id, mode, doc_ids: docId ? [Number(docId)] : null, as_of: when || null },
      (fn) => setTurns((t) => [...t.slice(0, -1), fn(t[t.length - 1])]), setSid);
    sessions.reload();
  };
  const mine = (sessions.data || []).filter((s) => s.workspace_id === ws.id);

  return (
    <Page title="Chat" sub="Answers are grounded in this workspace's documents, with page-level citations.">
      <ErrorNote error={err || sessions.error} />
      <div className="grid lg:grid-cols-4 gap-4">
        <div className="space-y-1">
          <Button small variant="ghost" className="w-full mb-2" onClick={() => { setSid(null); setTurns([]); }}><Plus className="w-3.5 h-3.5" />New conversation</Button>
          {mine.map((s) => (
            <div key={s.id} className={cx("group flex items-center rounded-lg text-xs", s.id === sid ? "bg-indigo-500/15 text-indigo-200" : "text-neutral-400 hover:bg-neutral-800/60")}>
              <button className="flex-1 text-left px-3 py-2 truncate" onClick={() => open(s.id)}>{s.title || "Untitled"}</button>
              <a aria-label="Export conversation as Word" title="Export as Word" href={`/api/v1/chat/export/${s.id}`} download className="px-1 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-indigo-300"><Download className="w-3.5 h-3.5" /></a>
              <button aria-label="Delete conversation" className="px-2 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-red-400" onClick={() => remove(s.id)}><Trash2 className="w-3.5 h-3.5" /></button>
            </div>
          ))}
          {!mine.length && !sessions.loading && <div className="text-xs text-neutral-500 px-1">No conversations yet.</div>}
        </div>
        <div className="lg:col-span-3 flex flex-col min-h-[60vh]">
          <div className="flex-1 space-y-5 pb-4">
            {!turns.length && <Empty title="Ask a question about your documents">Chat answers from retrieved passages. Agent mode can also run calculations and read-only SQL over uploaded tables.</Empty>}
            {turns.map((t, i) => t.role === "user"
              ? <div key={i} className="flex justify-end"><div className="max-w-[80%] rounded-2xl bg-indigo-600 text-white px-4 py-2 text-sm whitespace-pre-wrap">{t.content}</div></div>
              : <Answer key={i} turn={t} />)}
            <div ref={end} />
          </div>
          <form onSubmit={send} className="sticky bottom-0 bg-neutral-950/90 backdrop-blur border-t border-neutral-800 pt-3 space-y-2">
            <div className="flex gap-2">
              <Input autoFocus aria-label="Question" placeholder="Ask about your documents..." value={q} onChange={(e) => setQ(e.target.value)} maxLength={4000} />
              {busy ? <Button type="button" variant="ghost" onClick={stop}><Square className="w-4 h-4" />Stop</Button>
                : <Button type="submit" disabled={!q.trim()}><Send className="w-4 h-4" />Send</Button>}
            </div>
            <div className="flex gap-2 max-w-2xl">
              <Select aria-label="Mode" value={mode} onChange={(e) => setMode(e.target.value)}><option value="chat">Chat</option><option value="agent">Agent (tools)</option></Select>
              <Select aria-label="Limit to document" value={docId} onChange={(e) => setDocId(e.target.value)}>
                <option value="">All documents</option>
                {(docs.data || []).filter((d) => d.status === "ready").map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
              </Select>
              <Input type="date" className="w-40 focus-within:ring-2 focus-within:ring-indigo-500/50" aria-label="As of date (answer from the versions that stood then)" title="As of date: answer from the document versions that stood then" disabled={mode !== "chat"} max={new Date().toISOString().slice(0, 10)} value={asOf} onChange={(e) => setAsOf(e.target.value)} />
            </div>
          </form>
        </div>
      </div>
    </Page>
  );
}
