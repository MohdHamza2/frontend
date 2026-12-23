# BM25 or a learned sparse model (SPLADE)?

BEIR SciFact, 5,183 documents, 300 questions, the application's dense model (`bge-small-en-v1.5`), fusion by RRF, no reranking. CPU, 8 threads.

| Retrieval | R@1 | R@5 | MRR@10 | nDCG@10 | Indexing |
|---|---|---|---|---|---|
| Dense only | 0.603 | 0.787 | 0.685 | 0.720 | 10.7 documents/s |
| BM25 only (`Qdrant/bm25`) | 0.550 | 0.763 | 0.647 | 0.683 | 5,184 documents/s |
| SPLADE only (`prithivida/Splade_PP_en_v1`) | 0.603 | 0.793 | 0.681 | 0.709 | 5.6 documents/s |
| Dense + BM25 (shipped) | 0.613 | 0.810 | 0.705 | 0.741 | |
| Dense + SPLADE | 0.627 | 0.810 | 0.714 | 0.748 | |

Decision: BM25 stays. Fused with the dense model, SPLADE adds 0.007 nDCG@10 and nothing at R@5, which is within what 300 questions can resolve, and it halves indexing speed again on top of the dense model (it is as slow as the dense model itself, where BM25 is free). On its own SPLADE is clearly better than BM25, so it would be worth another look for a deployment without the dense model or with a GPU.
