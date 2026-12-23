"""How well does research mode find where two sources disagree, and what does the check against the sources' text add?

    python benchmarks/conflicts_eval.py [--n 20]        (needs the configured model; one call per case)

Each case is two short policy notes about the same subject. In half of them one value differs (a period, an amount, a
place, a rule); in the other half the notes agree and differ only in wording or in what else they mention. Reported:
how often a real difference is found (recall), how often a reported difference is real (precision), with the model's
proposals taken as they come and after the check that both sources carry the values named. Synthetic and deterministic
(fixed seed): it measures the mechanism, not real documents.
"""
import argparse
import os
import random
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="ragconf-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import agent, providers  # noqa: E402

FACTS = [("Invoices are payable within {} days of receipt.", ["30", "45", "60", "14"], "payment"),
         ("Either party may terminate with {} days written notice.", ["60", "90", "30", "120"], "termination"),
         ("The supplier's total liability is capped at {} the annual fees.", ["1x", "2x", "3x", "5x"], "liability"),
         ("Remote work is allowed on up to {} days per week.", ["2", "3", "4", "1"], "remote work"),
         ("Backups are kept for {} days.", ["35", "90", "14", "365"], "backups"),
         ("The travel budget per person is {} euros a year.", ["1,200", "1,800", "2,500", "900"], "travel"),
         ("Incidents of the highest severity are answered within {} minutes.", ["15", "30", "60", "10"], "incidents"),
         ("The agreement is governed by the laws of {}.", ["the Netherlands", "Belgium", "Ireland", "Sweden"], "law"),
         ("Passwords must be at least {} characters long.", ["12", "14", "16", "10"], "passwords"),
         ("New laptops are replaced every {} years.", ["3", "4", "5", "2"], "laptops")]
FILLER = ["Requests go to the service desk in writing.", "The steering group reviews this note every quarter.", "Exceptions need the approval of the department head.",
          "This note replaces earlier guidance on the subject.", "Questions go to the policy owner named in the register."]
REWORD = [("are payable", "must be paid"), ("may terminate", "can end the agreement"), ("is capped at", "is limited to"), ("is allowed", "is permitted"), ("are kept", "are retained"),
          ("per person", "for each employee"), ("are answered", "get a first answer"), ("is governed by", "falls under"), ("must be", "have to be"), ("are replaced", "get replaced")]


def cases(n: int, seed: int = 7):
    r, out = random.Random(seed), []
    for i in range(n):
        (tpl, values, topic), other = FACTS[i % len(FACTS)], FACTS[(i + 3) % len(FACTS)]
        a, b = r.sample(values, 2)
        differs = i % 2 == 0
        second = tpl.format(b if differs else a)
        if not differs:  # the same rule in other words
            for old, new in REWORD:
                second = second.replace(old, new)
        note = lambda body, year: {"filename": f"{topic.replace(' ', '_')}_{year}.txt", "context": f"Policy note ({year} edition)\n\n{body} {other[0].format(other[1][0])} {r.choice(FILLER)}"}  # noqa: E731
        out.append((differs, topic, [note(tpl.format(a), 2024), note(second, 2026)], (a, b)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    a = ap.parse_args()
    tally = {False: dict(tp=0, fp=0, fn=0), True: dict(tp=0, fp=0, fn=0)}  # keyed by "checked against the text"
    kept = providers.chat_json
    for differs, topic, pool, (va, vb) in cases(a.n):
        answer = kept([{"role": "user", "content": agent.CONFLICT_PROMPT + "\n\n".join(f"[{i}] ({r['filename']}) {r['context'][:900]}" for i, r in enumerate(pool, 1))}], "", 700, None)
        providers.chat_json = lambda *x, **k: answer  # one model call per case, judged both ways
        for check in (False, True):
            found = agent.find_conflicts(pool, "", None, check=check)
            right = [c for c in found if differs and va in c["a_value"] + c["b_value"] and vb in c["a_value"] + c["b_value"]]  # it names both values
            t = tally[check]
            t["tp"] += bool(right)
            t["fn"] += differs and not right
            t["fp"] += len(found) - len(right[:1])
        providers.chat_json = kept
    print(f"{a.n} cases, {a.n // 2 + a.n % 2} with a real difference; model: {providers.settings.llm_model}\n")
    print("| | differences found (recall) | reported differences that are real (precision) | wrong reports |\n|---|---|---|---|")
    for check, name in ((False, "the model's proposals as they come"), (True, "after the check against the sources' text")):
        t = tally[check]
        print(f"| {name} | {t['tp'] / max(1, t['tp'] + t['fn']):.3f} | {t['tp'] / max(1, t['tp'] + t['fp']):.3f} | {t['fp']} |")


if __name__ == "__main__":
    main()
