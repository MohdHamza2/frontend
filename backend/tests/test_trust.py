"""Claim-level checking: verdicts, the passage behind each, a citation put right, numbers, fallback, and the real model."""
import pytest

from app import providers, rag, trust
from app.config import settings

SRC = [{"context": "The warranty lasts 24 months from the date of purchase. Batteries are covered for 6 months only.", "filename": "warranty.txt", "section": ""},
       {"context": "Claims must be filed in writing. The service desk is in Leeds and answers within two working days.", "filename": "claims.txt", "section": ""}]


def fake(rules):
    """An entailment model that knows a few (premise words, hypothesis words) -> (entail, contradict) answers."""
    def nli(pairs, model="", max_len=512):
        return [next(((e, c) for pw, hw, e, c in rules if pw in p and hw in h), (0.02, 0.02)) for p, h in pairs]
    return nli


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(settings, "nli_model", "fake")
    monkeypatch.setattr(trust, "CAL", {})  # raw probabilities: the fitted curve belongs to the real model
    monkeypatch.setattr(providers, "nli_ready", lambda model="": True)

    def use(*rules):
        monkeypatch.setattr(providers, "nli", fake(rules))
    return use


def test_each_claim_gets_a_verdict_and_the_passage_that_decided_it(model):
    model(("24 months", "24 months", 0.97, 0.01), ("6 months", "12 months", 0.01, 0.98))
    ver = rag.verify("The warranty lasts 24 months [1]. Batteries are covered for 12 months [1]. The desk is open on public holidays as well [2].", SRC)
    a, b, c = ver["sentences"]
    assert ver["method"] == "entailment" and (a["verdict"], b["verdict"], c["verdict"]) == ("supported", "contradicted", "unverified")
    assert a["source"] == 1 and "24 months" in a["quote"] and a["supported"] is True
    assert b["against"] == 1 and "6 months" in b["against_quote"] and b["supported"] is False
    assert ver["citation_correctness"] == 0.33 and len(ver["unsupported"]) == 2 and ver["contradicted"] == ["Batteries are covered for 12 months."]
    assert 0 <= ver["answer_support"] <= 0.05 and rag.confidence(SRC, ver) == ver["answer_support"]  # one unsupported claim sinks the answer


def test_a_claim_carried_by_another_source_names_it(model):
    model(("in writing", "in writing", 0.96, 0.0))
    s = rag.verify("Claims must be filed in writing [1].", SRC)["sentences"][0]
    assert s["verdict"] == "unverified" and s["supported"] is False and s["elsewhere"] == 2 and "in writing" in s["elsewhere_quote"]


def test_an_uncited_claim_is_checked_against_every_source_and_stays_uncited(model):
    model(("Leeds", "Leeds", 0.95, 0.0))
    ver = rag.verify("The service desk that answers warranty questions is in Leeds.", SRC)
    assert ver["sentences"][0]["verdict"] == "supported" and ver["sentences"][0]["source"] == 2 and ver["uncited"] and ver["citation_correctness"] is None


def test_a_model_that_cannot_load_leaves_the_word_check(monkeypatch):
    monkeypatch.setattr(settings, "nli_model", "nobody/nothing")
    monkeypatch.setattr(providers, "nli_ready", lambda model="": True)
    monkeypatch.setattr(providers, "nli", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("could not fetch the model")))
    ver = rag.verify("The warranty lasts 24 months from the date of purchase [1].", SRC)
    assert ver["method"] == "words" and ver["citation_correctness"] == 1 and "answer_support" not in ver


def test_passages_keep_a_table_header_and_closest_picks_by_shared_words():
    table = "| Zone | Owner | Units |\n|---|---|---|\n" + "\n".join(f"| MU{i} | Owner {i} | {i * 10} |" for i in range(1, 15))
    ps = trust.passages(table)
    assert len(ps) > 1 and all(p.startswith("| Zone | Owner | Units |") for p in ps)
    text = "The pump runs at 40 bar. " * 3 + "The valve opens at 12 bar. Maintenance is due every 500 hours. The filter is replaced yearly."
    assert "500 hours" in trust.closest("Maintenance is due every 500 hours", [text], k=1)[0][1]
    assert trust.passages("") == [] and trust.closest("anything at all here", [""]) == []


def test_two_passages_that_contradict_each_other(model):
    model(("30 days", "45 days", 0.0, 0.97))
    got = trust.contradiction("Invoices are payable within 30 days of receipt by the customer.", "Invoices are payable within 45 days of receipt by the customer.")
    assert got["score"] == 0.97 and "30 days" in got["a_text"] and "45 days" in got["b_text"]
    assert trust.contradiction("Short.", "Also short.")["score"] == 0.0


def test_the_real_model_reads_support_and_contradiction():
    """Runs when the default model is in the local cache or can be fetched (CI caches it)."""
    if not settings.nli_model and not trust.DEFAULT_MODEL:
        pytest.skip("no entailment model configured")
    try:
        got = trust.check([("The warranty lasts 24 months.", [SRC[0]["context"]]), ("Batteries are covered for five years.", [SRC[0]["context"]]),
                           ("The chief executive is called Dana.", [SRC[0]["context"]]), ("The warranty lasts 36 months.", [SRC[0]["context"]])], model=trust.DEFAULT_MODEL)
    except RuntimeError as e:
        pytest.skip(f"model not available: {e}")
    assert got[0]["entail"] > 0.8 and got[1]["contra"] > 0.8 and got[2]["entail"] < 0.3 and got[2]["contra"] < 0.5
    assert got[3]["entail"] < 0.2 and got[3]["contra"] > 0.8  # a wrong figure is read as a contradiction, with no rule about numbers
    assert trust.support(got[0]["entail"], trust.DEFAULT_MODEL) > trust.support(got[2]["entail"], trust.DEFAULT_MODEL)


def test_cited_sources_from_different_documents_that_disagree_are_named(model):
    a = {"context": "Invoices are payable within 30 days of receipt by the customer.", "filename": "terms_2023.txt", "section": "", "doc_id": 1}
    b = {"context": "Invoices are payable within 45 days of receipt by the customer.", "filename": "terms_2024.txt", "section": "", "doc_id": 2}
    model(("30 days", "45 days", 0.0, 0.99), ("45 days", "30 days", 0.0, 0.99), ("30 days", "30 days", 0.97, 0.0), ("45 days", "45 days", 0.97, 0.0))
    ver = rag.verify("Invoices are payable within 30 days [1]. A later document says 45 days [2].", [a, b])
    got = rag.cited_conflicts(ver, [a, b])
    assert len(got) == 1 and (got[0]["a"], got[0]["b"]) == (1, 2) and "30 days" in got[0]["a_value"] and "45 days" in got[0]["b_value"]
    assert rag.cited_conflicts(ver, [a, {**b, "doc_id": 1}]) == []  # two passages of one document are not two sources
    assert rag.cited_conflicts(rag.verify("Invoices are payable within 30 days [1].", [a, b], lexical=True), [a, b]) == []


def test_two_texts_about_different_things_are_not_a_contradiction(model, monkeypatch):
    from app import providers
    asked = []
    monkeypatch.setattr(providers, "nli", lambda pairs, model="", max_len=512: asked.extend(pairs) or [(0.0, 0.97)] * len(pairs))  # the model says "contradiction" to everything
    a = "Cross-sectional data were collected from subjects of a community cohort study between 2009 and 2010 in the northern district."
    b = "A cross-sectional study was conducted in patients with diabetes recruited from an outpatient clinic of the teaching hospital."
    assert trust.contradiction(a, b)["score"] == 0.0 and not asked  # two studies: not the same subject, and the model is not even asked
    assert trust.contradiction(a, b, same=0)["score"] == 0.97 and asked
    got = trust.contradiction("The east depot is open to customers on Sundays throughout the year.", "The east depot is closed to customers on Sundays throughout the year.")
    assert got["score"] == 0.97 and got["shared"] >= 0.8


def test_the_language_model_decides_a_pair_only_when_it_says_same_thing_and_cannot_both_be_true(monkeypatch):
    from app import providers
    said = {}
    monkeypatch.setattr(providers, "chat_json", lambda messages, model="", max_tokens=0, usage=None, timeout=None: said)
    for reply, want in (({"same": True, "contradict": True}, True), ({"same": False, "contradict": True}, False), ({"same": True, "contradict": False}, False),
                        ({"same": "true", "contradict": "true"}, False), ({}, False)):  # words are not a yes; an unparseable reply is a no
        said.clear()
        said.update(reply)
        assert trust.confirm("The depot is open on Sundays.", "The depot is closed on Sundays.") is want

    monkeypatch.setattr(providers, "chat_json", lambda *a, **k: ["yes"])  # valid JSON that is not an object
    assert trust.confirm("a", "b") is False

    def down(*a, **k):
        raise providers.LLMDown("refused")

    monkeypatch.setattr(providers, "chat_json", down)
    assert trust.confirm("a", "b") is None


def test_a_claim_from_a_recording_is_cited_at_the_moment_it_is_said(model):
    ctx = "[0:12:30] Welcome to the review. [0:12:41] Stock accuracy was ninety seven percent. [0:12:52] The forklift lease ends in March."
    plain = "Welcome to the review. Stock accuracy was ninety seven percent. The forklift lease ends in March."
    assert trust.unmarked(ctx) == plain and trust.unmarked("Table [1] and [12:30] stay") == "Table [1] and [12:30] stay"
    assert trust.said_at(ctx, "Stock accuracy reached ninety seven percent", plain) == 12 * 60 + 41  # the sentence of the quote nearest the claim
    assert trust.said_at(ctx, "The forklift lease ends in March", "The forklift lease ends in March.") == 12 * 60 + 52
    assert trust.said_at(ctx, "anything", "Welcome to the review.") == 12 * 60 + 30
    assert trust.said_at("No marks in a written page.", "x", "No marks in a written page.") is None and trust.said_at(ctx, "x", "Words that are not there.") is None
    model(("ninety seven percent", "ninety seven percent", 0.97, 0.01))
    seen = []
    real = providers.nli
    providers.nli = lambda pairs, model="", max_len=512: seen.extend(pairs) or real(pairs)
    ver = rag.verify("[0:12:41] Stock accuracy was ninety seven percent [1].", [{"context": ctx, "filename": "review.mp3", "section": "at 0:12:30", "doc_id": 7}])
    s = ver["sentences"][0]
    assert s["verdict"] == "supported" and s["at"] == 12 * 60 + 41 and s["at_doc"] == 7
    assert not any("[0:12" in p or "[0:12" in h for p, h in seen) and "[0:12" not in s["quote"]  # the model reads the words, not the marks
    # a written page that happens to hold something shaped like a mark (a chat log) is not a recording, and its digits prove no figure
    log = rag.verify("Stock accuracy was ninety seven percent [1].", [{"context": ctx, "filename": "chat_log.md", "section": "", "doc_id": 8}])["sentences"][0]
    assert "at" not in log and log["verdict"] == "supported"
    settings.nli_model, keep = "", settings.nli_model
    try:
        assert not rag.verify("The lease ends in 41 days [1].", [{"context": ctx, "filename": "review.mp3", "section": "at 0:12:30", "doc_id": 7}])["sentences"][0]["supported"]
    finally:
        settings.nli_model = keep
    assert trust.unmarked("[" + "9" * 5000 + ":00:00] x").startswith("[9")  # not a mark, and no number to overflow


def test_a_reliability_cut_is_certified_only_with_enough_evidence():
    import random
    assert abs(trust._binom_cdf(2, 10, 0.1) - 0.9298) < 1e-3 and trust._binom_cdf(0, 30, 0.1) < 0.05
    # 200 answers scored high and all right, 100 scored low and half wrong: the cut falls between the two groups
    scores = [0.9 + i / 10000 for i in range(200)] + [0.3 + i / 10000 for i in range(100)]
    wrong = [False] * 200 + [i % 2 == 0 for i in range(100)]
    got = trust.risk_cut(scores, wrong, target=0.1)
    assert got and 0.3 < got["cut"] and got["accepted"] >= 200 and got["wrong"] / got["accepted"] <= 0.1
    assert trust.risk_cut(scores[:15], wrong[:15], 0.1) is None  # fifteen right answers prove nothing about one in ten
    assert trust.risk_cut(scores[:22], wrong[:22], 0.1)["accepted"] == 22  # twenty-two do, just
    assert trust.risk_cut([0.5] * 100, [i % 3 == 0 for i in range(100)], 0.1) is None  # a score that separates nothing
    # the promise itself: over many labelled samples from one population, the true share wrong above the chosen cut
    # exceeds the target in at most about `doubt` of them
    rng = random.Random(3)
    truth = lambda s: rng.random() < (1 - s) * 0.5  # noqa: E731  (an item with score s is wrong with probability (1 - s) / 2)
    broke = trials = 0
    for _ in range(200):
        sc = [rng.random() for _ in range(300)]
        got = trust.risk_cut(sc, [truth(x) for x in sc], target=0.15, doubt=0.1)
        if got:
            trials += 1
            broke += (1 - (got["cut"] + 1) / 2) * 0.5 > 0.15  # the true share wrong among scores in [cut, 1]
    assert trials > 150 and broke / trials <= 0.15


def test_an_evaluation_run_proposes_cuts_and_a_workspace_marks_answers_below_its_cut(admin, people, monkeypatch):
    from app import evals
    rows = [{"answerable": True, "abstained": False, "confidence": 0.9 + i / 1000, "correctness": 1.0, "answer_exact": 0.0} for i in range(60)]  # the judge outranks the text match
    rows += [{"answerable": True, "abstained": False, "confidence": 0.2 + i / 1000, "answer_exact": float(i % 2)} for i in range(40)]
    rows += [{"answerable": False, "abstained": False, "confidence": 0.1}, {"answerable": True, "abstained": True, "confidence": None},
             {"answerable": True, "abstained": False, "confidence": 0.5},
             {"answerable": True, "abstained": False, "confidence": 0.95, "correctness": 0.5}]  # answered an unanswerable question: wrong; abstained, unmarked, or judged with nothing to compare against: left out
    got = evals.reliability(rows)
    cut = got["cuts"]["0.1"]
    assert got["answers_marked"] == 101 and got["wrong"] == 21 and 0.2 < cut["cut"] < 0.9 and cut["accepted"] >= 60 and cut["wrong"] / cut["accepted"] <= 0.1
    assert got["cuts"]["0.2"]["accepted"] >= cut["accepted"] >= got["cuts"]["0.05"]["accepted"]  # a looser promise lets more answers through
    assert evals.reliability([{"answerable": True, "abstained": True}]) is None
    ws = admin.get("/workspaces").json()[0]
    assert admin.patch(f"/workspaces/{ws['id']}", json={"settings": {"min_confidence": 1.5}}).status_code == 422
    assert rag.ws_config(type("W", (), {"settings": {}}), {"min_score": float("nan"), "min_confidence": float("inf"), "top_k": 3}) == {**rag.ws_config(type("W", (), {"settings": {}})), "top_k": 3}
    assert admin.patch(f"/workspaces/{ws['id']}", json={"settings": {"min_confidence": 0.5}}).status_code == 200
    try:
        assert "below_cut" not in admin.ask("How many days of annual leave do employees get?")["final"]  # a quoted sentence: confident
        # the cut is the workspace's policy: someone who is not an admin cannot ask for an answer without it
        assert people[0].post("/chat/ask", json={"query": "How many days of annual leave do employees get?", "config": {"min_confidence": 0.0}}).status_code == 403
        monkeypatch.setattr(rag, "confidence", lambda results, ver: 0.4)
        low = admin.ask("How many days of annual leave do employees get?")["final"]
        assert low["below_cut"] == 0.5 and not low["abstained"]
    finally:
        assert admin.patch(f"/workspaces/{ws['id']}", json={"settings": {"min_confidence": 0.0}}).status_code == 200
    assert "below_cut" not in admin.ask("How many days of annual leave do employees get?")["final"]

