# Image search

Two public datasets, neither written for this project. Reproduce with `python benchmarks/visual_eval.py flickr` and `python benchmarks/visual_eval.py infovqa 120` (the second needs `pip install pyarrow`); both download their data from Hugging Face. Measured on one laptop CPU while other runs shared it.

## Photos: Flickr30k, 1K test split

1,000 photographs and their 5,000 captions (`nlphuji/flickr_1k_test_image_text_retrieval`), embedded through the application's own model calls (CLIP ViT-B/32, 512 dimensions).

| | Recall@1 | Recall@5 | Recall@10 |
|---|---|---|---|
| Caption → its photo | 0.588 | 0.834 | 0.901 |
| Photo → one of its captions | 0.793 | 0.950 | 0.981 |

52 ms to embed a photo, 16 ms to embed a question. These figures are in line with what is published for this model, which is the check that the models are wired up correctly.

## When to show a picture at all

A search always has a nearest picture; the question is whether it is a match. The score of a caption with its own photo was compared with the best score that 32 questions about text documents (this repository's benchmark) reach against the same 1,000 photos.

| Lowest score shown | True matches kept | Unrelated questions that still get a picture |
|---|---|---|
| 0.24 | 0.979 | 0.844 |
| 0.26 | 0.929 | 0.438 |
| 0.27 | 0.882 | 0.156 |
| **0.28 (default)** | 0.824 | 0.062 |
| 0.29 | 0.747 | 0 |
| 0.30 | 0.656 | 0 |

The two distributions overlap: no threshold keeps every match and shows nothing for an unrelated question. That is why pictures are shown beside an answer and never given to the language model as evidence.

## Infographics: InfoVQA (ViDoRe subsample)

120 infographics and one question each (`vidore/infovqa_test_subsampled`), uploaded through the API as image files and searched through the Search Explorer route. The question counts as answered when its infographic is among the first five results.

| Found in the first five by | Share of 120 questions |
|---|---|
| Text read from the image by OCR (the existing path) | 0.750 |
| Image search alone | 0.275 |
| Either | 0.783 |

Indexing took 12.5 s per infographic, nearly all of it OCR; a search took 1.3 s at the median with the reranker on.

What this shows, and does not:

- For pictures that are mostly text, OCR does the work and image search adds 3 points. This model sees a page at 224 pixels and cannot read it. Do not switch image search on for scanned reports and expect better answers.
- For photographs, drawings and diagrams with little or no text, image search finds what text search cannot see at all: such a picture previously could not be indexed.
- A model built for document pages (the ColPali family) would be the next step for charts and infographics. It was not adopted: it needs a GPU to index at a usable speed, and nothing here measures it.
- Charts and diagrams have no benchmark of their own here. Scanned documents are covered by OCR, not by image search.
