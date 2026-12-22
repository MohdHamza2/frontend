"use client";
import { GitCompare, Square } from "lucide-react";
import { useState } from "react";
import { Answer, Turn, useStream } from "@/components/Answer";
import { Button, Card, Empty, ErrorNote, Field, Input, Page, Select } from "@/components/ui";
import { J, useLoad } from "@/lib/api";
import { useApp } from "@/lib/app";

export default function Compare() {
  const { ws } = useApp();
  const docs = useLoad<J[]>(`/documents?workspace_id=${ws.id}`);
  const ready = (docs.data || []).filter((d) => d.status === "ready");
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  const [question, setQuestion] = useState("");
  const [turn, setTurn] = useState<Turn | null>(null);
  const { busy, run, stop } = useStream();
  const go = (e: React.FormEvent) => {
    e.preventDefault();
    if (!a || !b || a === b || busy) return;
    setTurn({ role: "assistant", content: "", status: "retrieving" });
    run("/compare", { doc_a: Number(a), doc_b: Number(b), question, workspace_id: ws.id }, (fn) => setTurn((t) => (t ? fn(t) : t)));
  };
  const pick = (value: string, set: (v: string) => void, label: string) => (
    <Field label={label}><Select value={value} onChange={(e) => set(e.target.value)} required>
      <option value="">Choose a document</option>{ready.map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}</Select></Field>
  );
  return (
    <Page title="Compare documents" sub="A cited side-by-side comparison of two documents, optionally focused on one question.">
      <ErrorNote error={docs.error} retry={docs.reload} />
      <Card>
        <form onSubmit={go} className="grid md:grid-cols-2 gap-4">
          {pick(a, setA, "Document A")}{pick(b, setB, "Document B")}
          <div className="md:col-span-2 flex gap-2 items-end">
            <div className="flex-1"><Field label="Focus (optional)"><Input placeholder="e.g. payment terms" value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={2000} /></Field></div>
            {busy ? <Button type="button" variant="ghost" onClick={stop}><Square className="w-4 h-4" />Stop</Button>
              : <Button type="submit" disabled={!a || !b || a === b}><GitCompare className="w-4 h-4" />Compare</Button>}
          </div>
          {a && a === b && <div className="md:col-span-2 text-xs text-amber-400">Choose two different documents.</div>}
        </form>
      </Card>
      {turn ? <Answer turn={turn} /> : <Empty title="Nothing compared yet">{ready.length < 2 ? "Index at least two documents in this workspace first." : "Pick two documents above."}</Empty>}
    </Page>
  );
}
