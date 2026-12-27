# Answers "as of" a date

`python benchmarks/temporal_eval.py`, run 26 December 2026. Retrieval step only: no language model is involved.

**Synthetic.** The script writes 20 policy documents and uploads each in three versions that differ in one figure and one
sentence. It shows that the mechanism returns the version that stood at a date and nothing from another era. It does not show
how well this works on real documents, whose versions differ in messier ways, and it does not measure answer wording.

| Top result states the figure of | As of the date | No date (current version only) |
|---|---|---|
| two versions ago | 20 / 20 | 0 / 20 |
| the previous version | 20 / 20 | 0 / 20 |
| the current version | 20 / 20 | 20 / 20 |

- Top result is the version that stood then: 60 / 60.
- Results that included a version from another era: 0 / 60.
- Median retrieval time: 116 ms as of a date, 118 ms without (embedded Qdrant, SQLite, one laptop).

What "as of" means here: the versions as this system held them at that time (when each was uploaded or synced), not the date a
policy took effect in the world. Older versions are kept in the index only up to `HISTORY_VERSIONS` (3 by default) per file, and
only for versions replaced after this feature was installed.

Related public work, not reproduced here: VersionRAG reports large gains from version-aware retrieval over flat retrieval
(https://arxiv.org/abs/2510.08109); TimeQA (https://github.com/wenhuchen/Time-Sensitive-QA) asks time-scoped questions over
Wikipedia and would be the next, independent test.
