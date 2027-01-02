import json
from pathlib import Path

import pytest

from scripts import benchmark_library_relevance as benchmark


def test_closed_pool():
    cases = json.loads(Path(benchmark.__file__).with_name("library_judgments.json").read_text())
    assert len({query for _, query, _, _ in cases}) == len(cases)
    for kind, relevant, original, variants in benchmark.plot_cases(cases):
        assert bool(variants) == (kind == "plot")
        if variants:
            assert {v.split(":")[0] for v in variants} == {"en", "hr", "ru"}
            assert any(v.endswith(original.query) for v in variants)
        assert relevant and set(relevant) <= set(benchmark.POOL)


def test_ranking_metrics():
    recall, precision, ndcg, first, overlap = benchmark.metrics([3, 2], [1, 2], [1, 2])
    assert (recall, precision, first, overlap) == (0.5, 0.1, 0, 0.5)
    assert ndcg == pytest.approx(0.386853, abs=1e-6)
    assert benchmark.metrics([], [2], []) == [0, 0, 0, 0, 1]


def test_both_comparisons_report_the_same_control(tmp_path, monkeypatch, capsys):
    from contextlib import nullcontext

    import numpy as np

    folder = tmp_path / "catalog"
    monkeypatch.setattr(benchmark.calibre, "FOLDER_FILE", tmp_path / "8" / "folder")
    monkeypatch.setattr(
        benchmark.bulk, "batches", lambda _: nullcontext(lambda texts: np.ones((len(texts), 384)))
    )
    monkeypatch.setattr(benchmark.discovery, "discover", lambda *args: ([], []))
    cases = json.loads(Path(benchmark.__file__).with_name("library_judgments.json").read_text())
    plots = [row for row in cases if row[0] == "plot"]
    benchmark.evaluate(tmp_path, folder, dict.fromkeys(benchmark.POOL), plots, (8,))
    benchmark.compare_translations(tmp_path, plots)
    lines = capsys.readouterr().out.splitlines()
    scores = [line.split("[")[1].split("]")[0] for line in lines if " all " in line]
    assert len(scores) == 3 and len(set(scores)) == 1
