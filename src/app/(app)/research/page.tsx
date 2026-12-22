"use client";
import { Search, Square } from "lucide-react";
import { useState } from "react";
import { Answer, Turn, useStream } from "@/components/Answer";
import { Button, Card, Empty, Input, Page } from "@/components/ui";
import { useApp } from "@/lib/app";

export default function Research() {
  const { ws } = useApp();
  const [q, setQ] = useState("");
  const [turn, setTurn] = useState<Turn | null>(null);
  const { busy, run, stop } = useStream();
  const go = (e: React.FormEvent) => {
    e.preventDefault();
    if (!q.trim() || busy) return;
    setTurn({ role: "assistant", content: "", status: "planning" });
    run("/chat/ask", { query: q.trim(), workspace_id: ws.id, mode: "research" }, (fn) => setTurn((t) => (t ? fn(t) : t)));
  };
  return (
    <Page title="Research" sub="Breaks a broad question into sub-questions, retrieves evidence for each and writes a cited report.">
      <Card>
        <form onSubmit={go} className="flex gap-2">
          <Input aria-label="Research question" placeholder="e.g. Compare the two vendor agreements on liability and termination" value={q} onChange={(e) => setQ(e.target.value)} maxLength={4000} />
          {busy ? <Button type="button" variant="ghost" onClick={stop}><Square className="w-4 h-4" />Stop</Button>
            : <Button type="submit" disabled={!q.trim()}><Search className="w-4 h-4" />Research</Button>}
        </form>
      </Card>
      {turn ? <Answer turn={turn} /> : <Empty title="No report yet">Research runs several retrieval passes, so it is slower than chat.</Empty>}
    </Page>
  );
}
