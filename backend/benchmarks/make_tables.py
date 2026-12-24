"""Generates the PDF table benchmark: PDFs whose facts are only in tables, the tables as ground truth, and questions.

    python benchmarks/make_tables.py            -> benchmarks/data/tables/{corpus/*.pdf, tables.json, questions.json}

Six layouts that occur in real documents, four documents each: a ruled grid, horizontal rules only, no rules at all,
cells with wrapped text, a grid with empty cells, and a table that continues on the next page (with and without a
repeated header row). Every question asks for one cell: "what is <column> for <row>". Deterministic (fixed seed).
"""
import json
import os
import random
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# EMBED_FONTS=1 writes the same tables with a TrueType font embedded (into data/tables_embedded), as most real PDFs have.
# The default uses the built-in Helvetica, which every reader substitutes with a font of its own: that changes how a page
# renders from one machine to the next, and with it what a layout model makes of a table without lines.
EMBED = os.environ.get("EMBED_FONTS") == "1"
OUT = Path(__file__).parent / "data" / ("tables_embedded" if EMBED else "tables")
FONT, BOLD = ("Vera", "VeraBd") if EMBED else ("Helvetica", "Helvetica-Bold")
STYLES = ["grid", "hrules", "borderless", "wrapped", "sparse", "multipage"]
R = random.Random(7)
S = getSampleStyleSheet()
if EMBED:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    pdfmetrics.registerFont(TTFont("Vera", "Vera.ttf"))
    pdfmetrics.registerFont(TTFont("VeraBd", "VeraBd.ttf"))
    for st in S.byName.values():
        if hasattr(st, "fontName"):
            st.fontName = BOLD if "Bold" in st.fontName else FONT
NOTES = ["Replace the seal kit and re-test under load before returning the unit to service",
         "Calibrate against the reference block at the start of every shift and log the reading",
         "Runs only on firmware 4.2 or later; older controllers need the bridge module fitted",
         "Schedule during the weekend window because the line has to be drained beforehand",
         "Approved by quality for lots made after March; earlier lots stay on manual inspection",
         "Needs two technicians: one at the panel and one at the valve for the whole procedure"]
PROSE = ("This section summarises the current state for the {topic} programme. The figures below were agreed in the last "
         "review and replace the ones circulated earlier. Questions about a single entry go to the owner named for it, "
         "and changes are recorded in the change log before the table is updated.")


def spec(style: str, n: int):
    """One table: (title, header, rows). Row keys are unique in the corpus, so a question identifies one row."""
    code = f"{style[:2].upper()}{n}"
    rows_n = 44 if style == "multipage" else R.randint(6, 9)
    kind = n % 3
    if kind == 0:
        title, header = f"Actuator specifications, series {code}", ["Model", "Payload (kg)", "Repeatability (mm)", "Reach (mm)", "Unit price (EUR)"]
        rows = [[f"{code}-A{i:02d}", str(R.randint(3, 60)), f"{R.randint(1, 9) / 100:.2f}", str(R.randrange(400, 2000, 10)), f"{R.randrange(4000, 90000, 50):,}"] for i in range(rows_n)]
    elif kind == 1:
        title, header = f"Regional results, plan {code}", ["Region", "Units sold", "Revenue (kEUR)", "Returns (%)", "Account owner"]
        owners = ["Ines Varga", "Tomas Reuter", "Mei Okafor", "Lars Nyström", "Priya Raman", "Sam Whitlock"]
        rows = [[f"{code} zone {i + 1}", str(R.randint(40, 990)), str(R.randint(100, 9000)), f"{R.randint(1, 90) / 10:.1f}", R.choice(owners)] for i in range(rows_n)]
    else:
        title, header = f"Maintenance schedule, line {code}", ["Task", "Interval (days)", "Duration (min)", "Parts cost (EUR)", "Crew"]
        rows = [[f"{code} task T{i + 1}", str(R.choice([7, 14, 30, 60, 90, 180])), str(R.randrange(15, 300, 5)), str(R.randint(0, 900)), R.choice(["Alpha", "Bravo", "Delta", "Night"])] for i in range(rows_n)]
    if style == "wrapped":
        header.append("Notes")
        rows = [r + [R.choice(NOTES)] for r in rows]
    if style == "sparse":  # empty cells: with text-only extraction the values after one shift a column to the left
        for r in rows:
            for j in R.sample([1, 2, 3], R.randint(1, 2)):
                r[j] = ""
    return title, header, rows


def build(style: str, n: int, path: Path):
    title, header, rows = spec(style, n)
    flow = [Paragraph(title, S["Heading1"]), Paragraph(PROSE.format(topic=title.split(",")[0].lower()), S["BodyText"]), Spacer(1, 10)]
    cell = (lambda v: Paragraph(v, S["BodyText"])) if style == "wrapped" else (lambda v: v)
    repeat = 1 if style != "multipage" or n % 2 == 0 else 0  # half the multi-page tables do not repeat their header
    t = Table([[cell(h) for h in header]] + [[cell(v) for v in r] for r in rows], repeatRows=repeat, colWidths=[70, 60, 70, 60, 70, 150] if style == "wrapped" else None)
    ts = [("FONTNAME", (0, 0), (-1, -1), FONT), ("FONTNAME", (0, 0), (-1, 0), BOLD), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if style in ("grid", "wrapped", "sparse", "multipage"):
        ts.append(("GRID", (0, 0), (-1, -1), 0.5, colors.black))
    elif style == "hrules":
        ts += [("LINEABOVE", (0, 0), (-1, 0), 1, colors.black), ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black), ("LINEBELOW", (0, -1), (-1, -1), 1, colors.black)]
    t.setStyle(TableStyle(ts))
    flow += [t, Spacer(1, 10), Paragraph("Entries not listed above are out of scope for this revision. " + PROSE.format(topic="follow-up"), S["BodyText"])]
    SimpleDocTemplate(str(path), pagesize=A4, title=title).build(flow)
    return title, header, rows


def main():
    (OUT / "corpus").mkdir(parents=True, exist_ok=True)
    tables, questions = [], []
    for style in STYLES:
        for n in range(1, 5):
            name = f"{style}_{n}.pdf"
            title, header, rows = build(style, n, OUT / "corpus" / name)
            tables.append({"filename": name, "style": style, "title": title, "header": header, "rows": rows})
            answerable = [(r, j) for r in rows for j in range(1, len(header)) if r[j]]
            if style == "sparse":  # the cells whose row has an empty cell before them: the ones a column shift gets wrong
                answerable = [(r, j) for r, j in answerable if "" in r[1:j]] or answerable
            if style == "multipage":  # rows that land on the continuation pages
                answerable = [(r, j) for r, j in answerable if rows.index(r) > 36]
            for r, j in R.sample(answerable, 3):
                questions.append({"question": f"In the table \"{title}\", what is the {header[j].lower()} for {r[0]}?", "expected": r[j],
                                  "qtype": style, "gold": [{"filename": name}]})
    (OUT / "tables.json").write_text(json.dumps(tables, indent=1, ensure_ascii=False), encoding="utf-8")
    (OUT / "questions.json").write_text(json.dumps(questions, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(tables)} documents, {len(questions)} questions in {OUT}")


if __name__ == "__main__":
    main()
