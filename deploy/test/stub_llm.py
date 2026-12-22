"""A deterministic stand-in for the model provider, for CI and smoke tests only. It is not a model: it answers with the
first sentence of the first source it was given and a citation, which is enough to exercise the whole request path
(retrieval, prompt, streaming, citations, storage) on a machine with no GPU. Answer quality is measured with a real
model (see backend/benchmarks)."""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def answer(body: dict) -> str:
    user = body["messages"][-1]["content"]
    user = user if isinstance(user, str) else " ".join(p.get("text", "") for p in user)
    if body.get("response_format"):
        if "sub-questions" in user:
            return json.dumps({"questions": [user.rsplit("Question: ", 1)[-1]]})
        if "faithfulness" in user:
            return json.dumps({"faithfulness": 1, "answer_relevance": 1, "correctness": 1})
        return json.dumps({"triples": []} if "triples" in user else {})
    m = re.search(r'<source id="1"[^>]*>\n(.*?)\n</source>', user, re.S)
    first = re.split(r"(?<=[.!?])\s", m.group(1).strip())[0] if m else ""
    return f"{first} [1]" if first else "I don't have enough evidence in the knowledge base to answer that."


class Handler(BaseHTTPRequestHandler):
    def _send(self, data: bytes, ctype="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(json.dumps({"data": [{"id": "stub"}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        text = answer(body)
        if not body.get("stream"):
            return self._send(json.dumps({"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode())
        parts = [text[i:i + 24] for i in range(0, len(text), 24)]
        self._send("".join(f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}\n\n" for p in parts).encode() + b"data: [DONE]\n\n", "text/event-stream")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
