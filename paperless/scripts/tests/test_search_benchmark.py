"""Percentiles must use real samples and negative search must remain measurable."""

# ruff: noqa: INP001

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/integration/support"))
from benchmark_metrics import public_search_cases
from benchmark_metrics import summarize_latencies


class SearchBenchmarkTests(unittest.TestCase):
    def test_nearest_rank_percentiles_and_throughput(self):
        samples = [number / 1000 for number in range(1, 101)]
        result = summarize_latencies(list(reversed(samples)))
        self.assertEqual(result["samples"], 100)
        self.assertEqual(result["p50_ms"], 50)
        self.assertEqual(result["p95_ms"], 95)
        self.assertEqual(result["p99_ms"], 99)
        self.assertAlmostEqual(result["throughput_requests_per_second"], 100 / 5.05)

    def test_invalid_samples_do_not_become_plausible_benchmark_results(self):
        for samples in ([], [0], [-1], [math.inf], [math.nan]):
            with self.subTest(samples=samples), self.assertRaises(ValueError):
                summarize_latencies(samples)

    def test_scenarios_include_negative_literal_metadata_and_pagination(self):
        cases = public_search_cases('Monthly "invoice"', "ação", 17, "absentterm")
        self.assertEqual(len({item["name"] for item in cases}), 12)
        self.assertEqual([c["name"] for c in cases if not c["positive"]], ["no_match"])
        params = {case["name"]: case["params"] for case in cases}
        self.assertEqual(params["content_literal"], {"content__icontains": "ação"})
        self.assertEqual(params["metadata_scope"]["id__in"], "17")
        self.assertEqual(params["small_page"]["page_size"], 1)
        self.assertEqual(params["title_phrase"]["query"], 'title:"Monthly invoice"')


if __name__ == "__main__":
    unittest.main()
