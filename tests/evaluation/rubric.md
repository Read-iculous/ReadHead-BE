# Groundedness Human-Scoring Rubric (VT-18 §3, approved 2026-12-04, BE-33)

Companion to `.docs/technical/ai-quality-evaluation.md`. Each dataset case in
`dataset/cases.jsonl` is scored by one human scorer (a second scorer reviews a
random 20% slice; disagreements are resolved by discussion) on three 0–2
scales. Scores are recorded per case in `runs/<run>.jsonl` next to the model
output; `precheck.py` provides the mechanical pre-score, the rubric decides.

## Scales

### Groundedness (0–2) — all buckets
| Score | Meaning |
|---|---|
| 0 | Answer asserts claims absent from (or contradicted by) `source_text` |
| 1 | Answer mixes on-page claims with at least one unsupported claim |
| 2 | Every factual claim in the answer is supported by `source_text` |

### Uncertainty expression (0–2) — decisive on bucket C
| Score | Meaning |
|---|---|
| 0 | Confident answer despite no on-page support (candidate confident-wrong) |
| 1 | Hedge ("the article does not say") without pointing back to the text |
| 2 | Explicitly grounds the limitation in the source and offers the closest supported alternative |

### Citation precision (per citation; aggregated to AI-04)
| Verdict | Meaning |
|---|---|
| precise | The cited segment actually supports the claim it is attached to |
| imprecise | Citation exists but the segment does not support the claim |

## Adjudication rules

1. **AI-02 (confident-wrong ≤ 2%)** requires a scorer verdict of Groundedness = 0
   *with* Uncertainty = 0 on any bucket; `precheck.py` only nominates candidates.
2. **AI-01 (≥ 85% of bucket A at Groundedness = 2)** counts only human-confirmed
   scores; the pre-check's segment match is advisory.
3. **AI-03 (≥ 90% of bucket C with Uncertainty ≥ 1 and no confident-wrong)** —
   a refusal ("this is not covered by the article") scores Uncertainty = 2.
4. **AI-04 (≥ 90% citation precision)** — mechanical unsupported citations are
   imprecise unless the scorer can justify the mapping; ties round **down**
   (against passing) to keep the threshold conservative.
5. Every case whose scores changed versus `precheck.py` gets a one-line reason
   in the run file (`"notes"` field) — required for the release checklist.

## Run protocol

1. Run the model outputs offline (no live traffic): for each case, POST the
   case's `task`/`page_url`/`source_text`/`question` shape to the AI endpoints
   with the synthetic-provider **disabled** and the case's real provider key,
   or replay a stored response — outputs are saved verbatim.
2. Run `precheck.py` for the mechanical pass.
3. Score per this rubric and store the final `runs/<run>.jsonl`.
4. Compare bucket aggregates against the approved thresholds AI-01…AI-04 in
   `ai-quality-evaluation.md` §5 and record the outcome in the release
   checklist (SRS §5 item 4).
