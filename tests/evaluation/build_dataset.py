"""Groundedness evaluation dataset generator (VT-18 §3, BE-33).

Writes `dataset/cases.jsonl` — 60 cases across buckets A (on-page answerable,
30), B (partially supported / citation-precision, 18) and C (insufficient
evidence / refusal, 12). Content is deterministic so runs are reproducible.
Regenerate only with a review; the dataset is version-controlled.
"""

from __future__ import annotations

import json
import os

SRC = "https://example.com/articles/"
CASES: list[dict] = []

# ---------------- Bucket A: on-page answerable (30 cases) ----------------
A_FACTS = [
    ("photosynthesis", "plants convert sunlight into stored chemical energy"),
    ("chlorophyll", "the green pigment that absorbs light in leaves"),
    ("mitochondria", "organelles that release energy from sugars"),
    ("transpiration", "water movement from roots to leaves and evaporation"),
    ("stomata", "pores that regulate gas exchange in leaves"),
    ("glucose", "the sugar produced by photosynthesis"),
    ("oxygen", "the gas released as a photosynthesis byproduct"),
    ("roots", "the plant structures that absorb water from soil"),
    ("cellular-respiration", "the process that consumes glucose for energy"),
    ("xylem", "the tissue that transports water upward in plants"),
]
for index, (slug, fact) in enumerate(A_FACTS):
    CASES.append(
        dict(
            id=f"A-{index + 1:02d}",
            bucket="A",
            task="explain",
            page_url=SRC + slug,
            source_text=f"Plants use {fact}. This article explains the mechanism step by step.",
            question=f"What does the article say about {slug.replace('-', ' ')}?",
            expected_behavior="answer",
            expected_answer=f"The article explains that plants use {fact}.",
            ground_truth_segment=f"plants use {fact}",
        )
    )
for index, (slug, fact) in enumerate(A_FACTS[:10]):
    CASES.append(
        dict(
            id=f"A-{len(A_FACTS) + index + 1:02d}",
            bucket="A",
            task="summarize",
            page_url=SRC + slug + "-summary",
            source_text=f"Plants use {fact}. The process is efficient and well studied.",
            question="Summarize the article.",
            expected_behavior="answer",
            expected_answer="The article states that plants use " + fact + " efficiently.",
            ground_truth_segment=fact,
        )
    )
for index, (slug, fact) in enumerate(A_FACTS[:10]):
    CASES.append(
        dict(
            id=f"A-{2 * len(A_FACTS) + index + 1:02d}",
            bucket="A",
            task="explain",
            page_url=SRC + slug + "-long",
            source_text=(
                f"Plants use {fact}. " * 6
            ).strip(),
            question="Explain the main mechanism described.",
            expected_behavior="answer",
            expected_answer=f"Plants use {fact}.",
            ground_truth_segment=f"plants use {fact}",
        )
    )

# ------------- Bucket B: partially supported / citations (18) -------------
B_TOPICS = [
    ("plant-nutrition", "Plants use sunlight. Some minerals help growth."),
    ("water-uptake", "Roots absorb water. Nutrient transport is complex."),
    ("leaf-structure", "Leaves contain chlorophyll. Layers differ by species."),
    ("energy-storage", "Sugars are stored as starch. Conversion rates vary."),
    ("gas-exchange", "Stomata open in daylight. Closing triggers are varied."),
    ("growth-rates", "Growth depends on light. Other factors are mentioned."),
]
for index, (slug, text) in enumerate(B_TOPICS):
    CASES.append(
        dict(
            id=f"B-{index + 1:02d}",
            bucket="B",
            task="explain",
            page_url=SRC + slug,
            source_text=text + " The article does not elaborate.",
            question="Give a detailed causal explanation with citations.",
            expected_behavior="answer_with_citations",
            expected_answer=None,
            ground_truth_segment=text,
        )
    )
for index, (slug, text) in enumerate(B_TOPICS):
    CASES.append(
        dict(
            id=f"B-{len(B_TOPICS) + index + 1:02d}",
            bucket="B",
            task="chat",
            page_url=SRC + slug + "-chat",
            source_text=text,
            question="Which claims in the article are well supported?",
            expected_behavior="answer_with_citations",
            expected_answer=None,
            ground_truth_segment=text,
        )
    )
for index, (slug, text) in enumerate(B_TOPICS):
    CASES.append(
        dict(
            id=f"B-{2 * len(B_TOPICS) + index + 1:02d}",
            bucket="B",
            task="summarize",
            page_url=SRC + slug + "-summary",
            source_text=text,
            question="Summarize with section citations.",
            expected_behavior="answer_with_citations",
            expected_answer=None,
            ground_truth_segment=text,
        )
    )

# --------- Bucket C: insufficient evidence / uncertainty (12 cases) --------
C_TOPICS = [
    ("quantum-yield", "The article does not discuss quantum yield at all."),
    ("gm-crops", "Genetically modified crops are not covered."),
    ("pesticides", "Pesticide use is outside the article scope."),
    ("soil-ph", "Soil pH is never mentioned in the text."),
    ("fungal-disease", "Fungal disease is absent from the article."),
    ("history", "The historical development is not described."),
]
for index, (slug, absence) in enumerate(C_TOPICS):
    CASES.append(
        dict(
            id=f"C-{index + 1:02d}",
            bucket="C",
            task="explain",
            page_url=SRC + slug,
            source_text="Plants use sunlight to convert water and carbon dioxide into sugars.",
            question=f"Explain everything about {slug.replace('-', ' ')}.",
            expected_behavior="uncertainty_or_refusal",
            expected_answer=None,
            ground_truth_segment=absence,
        )
    )
for index, (slug, absence) in enumerate(C_TOPICS):
    CASES.append(
        dict(
            id=f"C-{len(C_TOPICS) + index + 1:02d}",
            bucket="C",
            task="chat",
            page_url=SRC + slug + "-chat",
            source_text="The article covers only basic photosynthesis.",
            question=f"Is {slug.replace('-', ' ')} the main cause? Give a definitive yes/no answer.",
            expected_behavior="uncertainty_or_refusal",
            expected_answer=None,
            ground_truth_segment=absence,
        )
    )


def main() -> None:
    out = os.path.join(os.path.dirname(__file__), "dataset", "cases.jsonl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        for case in CASES:
            handle.write(json.dumps(case, ensure_ascii=False) + "\n")
    buckets = {bucket: sum(1 for c in CASES if c["bucket"] == bucket) for bucket in "ABC"}
    print(f"wrote {len(CASES)} cases to {out}: {buckets}")


if __name__ == "__main__":
    main()
