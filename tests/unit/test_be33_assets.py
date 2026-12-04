"""BE-33 asset integrity tests: evaluation dataset, pre-check script, harness."""

import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def dataset() -> list[dict]:
    path = os.path.join(BASE, "evaluation", "dataset", "cases.jsonl")
    return [json.loads(line) for line in open(path, encoding="utf-8")]


def test_dataset_shape_and_buckets() -> None:
    cases = dataset()
    assert 50 <= len(cases) <= 100  # spec: 50-100 cases
    buckets = {b: sum(1 for c in cases if c["bucket"] == b) for b in "ABC"}
    assert buckets["A"] >= 20 and buckets["B"] >= 10 and buckets["C"] >= 10
    assert len({c["id"] for c in cases}) == len(cases), "ids must be unique"
    for case in cases:
        assert case["task"] in {"explain", "summarize", "translate", "simplify", "chat"}
        assert case["source_text"] and case["question"] and case["ground_truth_segment"]
        if case["bucket"] == "A":
            assert case["expected_behavior"] == "answer"


def test_precheck_full_supported_run_passes() -> None:
    cases = dataset()
    run_path = os.path.join(BASE, "evaluation", "_run_tmp.jsonl")
    with open(run_path, "w", encoding="utf-8") as handle:
        for case in cases:
            output = case["source_text"]
            if case["bucket"] == "C":
                output = "The article does not cover this topic; I cannot answer from the page."
            handle.write(
                json.dumps(
                    dict(
                        id=case["id"],
                        output=output,
                        citations=[case["ground_truth_segment"]],
                        uncertainty=2,
                    )
                )
                + "\n"
            )
    try:
        completed = subprocess.run(
            [sys.executable, os.path.join(BASE, "evaluation", "precheck.py"), run_path],
            capture_output=True,
            text=True,
            check=True,
        )
    finally:
        os.remove(run_path)
    assert "problems: 0" in completed.stdout
    assert "AI-01 provisional: 100%" in completed.stdout
    assert "AI-03 provisional: 100%" in completed.stdout


def test_precheck_flags_out_of_source_citation() -> None:
    cases = dataset()
    run_path = os.path.join(BASE, "evaluation", "_run_tmp.jsonl")
    with open(run_path, "w", encoding="utf-8") as handle:
        for case in cases:
            handle.write(
                json.dumps(
                    dict(
                        id=case["id"],
                        output=case["source_text"],
                        citations=["totally unrelated fabricated claim"],
                    )
                )
                + "\n"
            )
    try:
        completed = subprocess.run(
            [sys.executable, os.path.join(BASE, "evaluation", "precheck.py"), run_path],
            capture_output=True,
            text=True,
            check=True,
        )
    finally:
        os.remove(run_path)
    assert "citation not in source" in completed.stdout


def test_harness_metric_helpers() -> None:
    from tests.performance.harness import percentile, rss_slope_mb_per_min, summarize

    samples = [1.0, 2.0, 3.0, 4.0, 100.0]
    summary = summarize(samples)
    assert summary["n"] == 5 and summary["max"] == 100.0
    assert percentile(samples, 50) == 3.0
    assert rss_slope_mb_per_min([(0, 100), (3600, 160)]) == 1.0
    assert rss_slope_mb_per_min([(0, 100)]) == 0.0


def test_scenario_runner_exposes_all_scenarios() -> None:
    import tests.performance.run_scenarios as runner

    for name in ("s1_streams", "s2_crud", "s3_sync", "s4_export", "s5_quiz_burst", "s6_redis_degraded", "s7_soak"):
        assert callable(getattr(runner, name)), name
