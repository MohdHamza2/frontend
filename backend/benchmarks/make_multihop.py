"""Generates the multi-hop benchmark: questions whose answer needs two documents joined by a person the question
does not name.

    python benchmarks/make_multihop.py        -> benchmarks/data/multihop/{corpus/*.txt, questions.json}

Each chain is two documents: a programme note naming its lead, and a staff note saying where that person works and
who they report to. "Which office does the lead of the Kestrel programme work from?" finds the first by its words;
the second shares no distinguishing word with the question, only the name that the first document supplies.
Recall counts both documents, so finding only the programme note scores 0.5. Deterministic (fixed seed).

    python benchmarks/make_multihop.py --aliases   -> benchmarks/data/multihop_alias/...

The same chains, but the staff note writes the person's name another way than the programme note does: with a title,
as an initial and surname, surname first, in capitals, or as a title and surname. This is what entity resolution is for.
"""
import json
import random
import sys
from pathlib import Path

ALIASES = "--aliases" in sys.argv
OUT = Path(__file__).parent / "data" / ("multihop_alias" if ALIASES else "multihop")
VARIANTS = [lambda f, l: f"Dr. {f} {l}", lambda f, l: f"{f[0]}. {l}", lambda f, l: f"{l}, {f}", lambda f, l: f"{f} {l}".upper(), lambda f, l: f"Dr {l}"]  # noqa: E741
R = random.Random(11)
FIRST = ["Ines", "Tomas", "Mei", "Lars", "Priya", "Sam", "Noor", "Elena", "Kofi", "Hana", "Jonas", "Amara", "Viktor", "Leila", "Mateo", "Sofia", "Anders", "Yuki", "Dalia", "Rafael"]
LAST = ["Varga", "Reuter", "Okafor", "Nystrom", "Raman", "Whitlock", "Haddad", "Marchetti", "Mensah", "Sato", "Keller", "Diallo", "Petrov", "Farouk", "Alvarez", "Lindqvist", "Brandt", "Tanaka", "Nasser", "Coelho"]
PROGRAMMES = ["Kestrel", "Juniper", "Halcyon", "Meridian", "Tamarack", "Osprey", "Larkspur", "Cobalt", "Saffron", "Bramble", "Quillon", "Marlow", "Vesper", "Arden", "Fennel", "Garnet", "Pallas", "Rowan", "Sorrel", "Thistle"]
CITIES = ["Lyon", "Tampere", "Porto", "Graz", "Leuven", "Gdansk", "Bergen", "Aarhus", "Valencia", "Bologna", "Utrecht", "Cork", "Malmo", "Brno", "Basel", "Nantes", "Turku", "Ghent", "Kaunas", "Split"]


def main():
    (OUT / "corpus").mkdir(parents=True, exist_ok=True)
    people = [f"{a} {b}" for a, b in zip(R.sample(FIRST, 20), R.sample(LAST, 20))]
    managers = [f"{a} {b}" for a, b in zip(R.sample(FIRST, 20), R.sample(LAST, 20))]
    cities, budgets = R.sample(CITIES, 20), R.sample(range(120, 980, 10), 20)
    questions = []
    for i, prog in enumerate(PROGRAMMES):
        note, staff = f"programme_{prog.lower()}.txt", f"staff_{i + 1:02d}.txt"
        (OUT / "corpus" / note).write_text(
            f"Programme note: {prog}\n\nThe {prog} programme is led by {people[i]}. It was approved in the spring review with a budget of {budgets[i]} thousand euros "
            f"and reports its progress to the steering group every six weeks. Requests for scope changes go to the programme lead in writing.\n", encoding="utf-8")
        (OUT / "corpus" / staff).write_text(
            f"Staff note\n\n{VARIANTS[i % len(VARIANTS)](*people[i].split()) if ALIASES else people[i]} works from the {cities[i]} office and reports to {managers[i]}. Working hours follow the local calendar of that office, "
            f"and travel between sites is booked through the regional coordinator.\n", encoding="utf-8")
        gold = [{"filename": note}, {"filename": staff}]
        questions.append({"question": f"Which office does the lead of the {prog} programme work from?", "expected": cities[i], "qtype": "two-hop: office", "gold": gold})
        questions.append({"question": f"Who does the lead of the {prog} programme report to?", "expected": managers[i], "qtype": "two-hop: manager", "gold": gold})
    (OUT / "questions.json").write_text(json.dumps(questions, indent=1), encoding="utf-8")
    print(f"{2 * len(PROGRAMMES)} documents, {len(questions)} questions in {OUT}")


if __name__ == "__main__":
    main()
