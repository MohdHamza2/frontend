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
    monkeypatch.setattr(providers, "nli", lambda pairs, model="", max_len=512: [(0.0, 0.97)] * len(pairs))  # the model says "contradiction" to everything
    a = "Cross-sectional data were collected from subjects of a community cohort study between 2009 and 2010 in the northern district."
    b = "A cross-sectional study was conducted in patients with diabetes recruited from an outpatient clinic of the teaching hospital."
    assert trust.contradiction(a, b)["score"] == 0.0 and trust.contradiction(a, b, same=0)["score"] == 0.97  # two studies: not the same subject
    got = trust.contradiction("The east depot is open to customers on Sundays throughout the year.", "The east depot is closed to customers on Sundays throughout the year.")
    assert got["score"] == 0.97 and got["shared"] >= 0.8
