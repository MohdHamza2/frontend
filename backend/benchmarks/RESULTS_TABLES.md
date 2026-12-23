# PDF tables

Reproduce: `python benchmarks/make_tables.py` writes 24 PDFs (six layouts, four each) with known cell values and 72 questions; `python benchmarks/tables_eval.py` scores extraction without a model; `run_benchmark.py --corpus benchmarks/data/tables/corpus --questions benchmarks/data/tables/questions.json --quick --generate` answers the questions end to end. Measured on one laptop CPU.

## Extraction: share of cells recovered in the right row and column

| Layout | Page text only (`PDF_TABLES=off`) | Ruled-line reader (`ruled`, default) | Docling (`docling`) |
|---|---|---|---|
| grid (all lines drawn) | 0 | 1.000 | 1.000 |
| wrapped (cells with line breaks) | 0 | 1.000 | 1.000 |
| sparse (empty cells) | 0 | 1.000 | 1.000 |
| multipage (continues over a page break) | 0 | 1.000 | 1.000 |
| hrules (horizontal lines only) | 0 | 0 | 1.000 |
| borderless (aligned by whitespace) | 0 | 0 | 1.000 |
| **all** | 0 | 0.805 | 1.000 |
| time per page | 6 ms | about 30 ms | about 3.7 s |
| tables reported in 2 PDFs that have none | 0 | 0 | not measured |

Docling was run through the application's parser with a local install (`requirements-docling.txt`, 1.6 GB); before continuation tables were stitched it scored 0.864 on the multipage layout.

## Answers: 72 questions, default retrieval, `qwen3:8b`

| | Page text only | Ruled-line reader |
|---|---|---|
| Expected value present in the answer | 0.764 | **1.000** |
| ... multipage | 0.000 | 1.000 |
| ... sparse | 0.583 | 1.000 |
| ... grid, wrapped, hrules, borderless | 1.000 | 1.000 |
| Recall@5 | 1.000 | 1.000 |
| Citation check passed | 1.000 | 0.958 |

What this shows, and does not:

- Page text loses a table in two cases: the header does not repeat on the next page (the model cannot tell which column a number belongs to), and empty cells collapse so values shift columns. Reading the cells fixes both.
- The two layouts the ruled reader cannot see (hrules, borderless) are still answered from page text here, because these tables are small, complete and on one page. With empty cells or page breaks they would fail like the cases above; that is what Docling is for.
- Two changes were needed besides reading cells. A table is named after its caption or page title: named "Table on page 1", the right table ranked first for 72% of questions, and recall@5 was 0.722. And the citation check now counts the heading shown with a source: before that it failed 22% of correct answers that quoted the table's name.
- The corpus is synthetic and small. It measures whether cells survive parsing, not how real-world reports look.
