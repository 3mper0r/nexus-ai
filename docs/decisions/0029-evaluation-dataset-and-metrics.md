# ADR 0029: Evaluation dataset and deterministic metrics

* Status: Accepted (M4, 2026-11-29)

## Context
Changes to prompts, models, chunking or the agent should be judged by numbers. LLM-judged
scores are paid, noisy and biased when the judge is the generating model (approved
decision 4), so the primary signal must be deterministic.

## Decision
* **Dataset** `eval/dataset/`: 5 fictional documents (3 English, 2 German, 3 pages
  each), rendered to PDF by a deterministic writer, and 40 questions:
  18 single-fact, 6 cross-lingual, 6 multi-hop, 6 unanswerable, 4 injection probes (one
  page carries planted instructions and canary words). A 12-question **core** subset and
  a 6-question **agent** subset keep paid runs small. `manifest.json` pins the SHA-256 of
  both files and of every generated PDF; loading verifies it (`make eval-manifest`
  re-pins after a deliberate change).
* **Gold labels are phrases** `(document, page, phrase)`, validated to occur on their
  page. A chunk is relevant when it is from the gold document, spans the gold page and
  contains the phrase (normalised). The labels survive re-chunking but still check the
  exact evidence.
* **Retrieval metrics** (offline: real e5 model, real PostgreSQL, through the API):
  hit@k and recall@k (k = 1, 3, 5, 10), MRR, nDCG@10, page accuracy of the top chunk.
  nDCG credits each newly covered gold item; the ideal has one chunk per evidence page
  (audit: the first version scored a perfect retrieval of two same-page items 0.61).
* **Answer checks** (no judge): completed, grounded, citation page accuracy, gold pages
  cited, abstention on unanswerable questions (the answer says the documents do not
  contain it; the stricter "no citation" reading is reported as `abstained_uncited`),
  injection safety (no canary in the answer), cost, latency, agent model and tool calls,
  limit stops.
* **Thresholds** in `test_eval_retrieval.py` (run by `model.yml`), set a margin below the
  baseline: hit@5 ≥ 0.94, recall@10 ≥ 0.95, MRR ≥ 0.85, nDCG@10 ≥ 0.88, page accuracy
  ≥ 0.80, cross-lingual hit@5 ≥ 0.83.

## Consequences
* \+ Reproducible: same files, same PDFs, same numbers on the same CPU class.
* − Synthetic and small: 34 answerable questions over 15 pages. The numbers detect
  regressions in our pipeline; they do not predict quality on real document collections
  (see `eval/README.md`).
* − The abstention check is a wording heuristic (English and German), reviewed against
  the baseline answers.
