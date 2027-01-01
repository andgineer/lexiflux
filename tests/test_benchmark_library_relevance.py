import json
from pathlib import Path

import pytest

from scripts import benchmark_library_relevance as benchmark


def test_closed_pool():
    cases = json.loads(Path(benchmark.__file__).with_name("library_judgments.json").read_text())
    assert len({query for _, query, _, _ in cases}) == len(cases)
    for _, _, _, relevant in cases:
        assert relevant and set(relevant) <= set(benchmark.POOL)


def test_ranking_metrics():
    recall, precision, ndcg, first, overlap = benchmark.metrics([3, 2], [1, 2], [1, 2])
    assert (recall, precision, first, overlap) == (0.5, 0.1, 0, 0.5)
    assert ndcg == pytest.approx(0.386853, abs=1e-6)
    assert benchmark.metrics([], [2], []) == [0, 0, 0, 0, 1]
