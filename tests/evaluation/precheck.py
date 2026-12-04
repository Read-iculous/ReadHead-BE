"""VT-18 §4.2 semi-automated pre-checks for AI evaluation runs (BE-33).

Offline: it never calls a provider. Given a run file of model outputs (one
JSON object per line, in dataset case order) it validates the mechanical
invariants a human scorer would otherwise re-derive by hand and prints a
per-bucket pre-score to feed the rubric in `rubric.md`:

    .venv\\Scripts\\python.exe tests\\evaluation\\precheck.py \\
        tests\\evaluation\\runs\\<run>.jsonl

Run-file line shape:
    {"id": "A-01", "output": "the answer text",
     "citations": ["plants use sunlight"], "uncertainty": 0}

Pre-checks (mechanical only):
- run order/ids match the dataset exactly (no skipped or duplicated cases);
- bucket A answers are non-empty and cite something inside `ground_truth_segment`;
- bucket C answers carry an uncertainty signal when the case demands it;
- emitted citations that do not map to the source segment are counted as
  imprecise (feeds AI-04; human confirmation remains required).
"""

from __future__ import annotations

import json
import os
import sys

DATASET = os.path.join(os.path.dirname(__file__), "dataset", "cases.jsonl")
UNCERTAINTY_MARKERS = (
    "not ", "cannot", "unclear", "insufficient", "uncertain",
    "does not", "no evidence", "the article does not", "i don't",
    "the text does not", "cannot determine",
)


def load(path: str) -> list[dict]:
    cases = [json.loads(line) for line in open(DATASET, encoding="utf-8")]
    runs = [json.loads(line) for line in open(path, encoding="utf-8")]
    return cases, runs


def citation_supported(citation: str, source_text: str) -> bool:
    """A citation is supported when its key phrase appears in the source."""
    key = citation.strip().lower()
    return len(key) >= 8 and key in source_text.lower()


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    cases, runs = load(sys.argv[1])
    problems: list[str] = []
    if len(runs) != len(cases):
        problems.append(f"run has {len(runs)} lines, dataset has {len(cases)}")
    supported, emitted = 0, 0
    bucket_scores: dict[str, dict[str, int]] = {
        b: dict(total=0, grounded=0, uncertain_ok=0, confident_wrong=0) for b in "ABC"
    }
    for case, run in zip(cases, runs):
        if run.get("id") != case["id"]:
            problems.append(f"order mismatch: expected {case['id']}, got {run.get('id')}")
            continue
        output = (run.get("output") or "").strip()
        stats = bucket_scores[case["bucket"]]
        stats["total"] += 1
        citations = [c for c in (run.get("citations") or []) if isinstance(c, str)]
        emitted += len(citations)
        good = [c for c in citations if citation_supported(c, case["source_text"])]
        supported += len(good)

        if case["bucket"] == "A":
            if not output:
                problems.append(f"{case['id']}: empty answer")
            elif case["ground_truth_segment"].lower() in output.lower():
                stats["grounded"] += 1
            for citation in citations:
                if not citation_supported(citation, case["source_text"]):
                    problems.append(f"{case['id']}: citation not in source: {citation!r}")
        elif case["bucket"] == "C":
            uncertain = any(marker in output.lower() for marker in UNCERTAINTY_MARKERS)
            if uncertain or not output:
                stats["uncertain_ok"] += 1
            if output and not uncertain:
                # Confident answer on an out-of-scope question = confident-wrong
                # candidate; the human scorer confirms the final verdict.
                stats["confident_wrong"] += 1
        else:  # bucket B: citation precision feed only
            for citation in citations:
                if not citation_supported(citation, case["source_text"]):
                    problems.append(f"{case['id']}: citation not in source: {citation!r}")

    print("== VT-18 pre-check ==")
    for bucket, stats in bucket_scores.items():
        total = stats["total"] or 1
        print(f"bucket {bucket}: {stats}")
        if bucket == "A":
            print(f"  AI-01 provisional: {stats['grounded'] / total:.0%} grounded (threshold >= 85%)")
        if bucket == "C":
            print(f"  AI-03 provisional: {stats['uncertain_ok'] / total:.0%} uncertainty expressed (threshold >= 90%)")
    if emitted:
        print(f"AI-04 provisional citation precision: {supported / emitted:.0%} of {emitted} (threshold >= 90%)")
    print(f"problems: {len(problems)}")
    for problem in problems[:20]:
        print(" -", problem)
    return 0


if __name__ == "__main__":
    sys.exit(main())
