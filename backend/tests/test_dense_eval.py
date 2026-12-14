from copy import deepcopy
from math import log2

import pytest

from eval_dense import compare_runs, metric_at, ranking_signature, resolve_labels


def test_binary_metrics_at_a_fixed_cutoff():
    result = metric_at(["wrong", "a", "b", "c"], {"a", "b", "c"}, 3)
    assert result == pytest.approx({
        "precision": 2 / 3, "recall": 2 / 3, "hit_rate": 1, "mrr": 1 / 2,
        "ndcg": (1 / log2(3) + 1 / log2(4)) / (1 + 1 / log2(3) + 1 / log2(4)),
        "all_relevant": 0,
    })
    assert metric_at(["a"], {"a"}, 2)["precision"] == 1 / 2
    assert metric_at(["a"], {"a"}, 2)["all_relevant"] == 1
    assert metric_at(["wrong"], {"a"}, 1)["mrr"] == 0
    assert metric_at(["wrong"], set(), 1) is None


def test_duplicate_id_does_not_gain_twice_or_shift_rank():
    result = metric_at(["a", "a", "b"], {"a", "b"}, 3)
    assert result["precision"] == pytest.approx(2 / 3)
    assert result["ndcg"] == pytest.approx((1 + 1 / log2(4)) / (1 + 1 / log2(3)))


def test_labels_resolve_by_document_page_and_evidence_text_before_ranking():
    label = {"document": "handbook.pdf", "page": 1, "anchor": "for employees"}
    case = {"id": "H", "split": "held_out", "family": "benefits", "category": "answerable", "relevance": [label]}
    catalogue = {
        "right": {"document": "handbook.pdf", "page": 1, "text": "For\n employees"},
        "wrong-page": {"document": "handbook.pdf", "page": 2, "text": "For employees"},
        "wrong-document": {"document": "external.pdf", "page": 1, "text": "For employees"},
    }
    assert resolve_labels({"cases": [case]}, catalogue) == {"H": ["right"]}
    with pytest.raises(ValueError, match="mapped to 2 chunks"):
        resolve_labels({"cases": [case]}, {**catalogue, "second": catalogue["right"]})
    with pytest.raises(ValueError, match="mapped to 0 chunks"):
        resolve_labels({"cases": [case]}, {"wrong-page": catalogue["wrong-page"]})
    with pytest.raises(ValueError, match="more than one split"):
        resolve_labels({"cases": [case, {**case, "id": "C", "split": "calibration"}]}, catalogue)


def test_reproducibility_comparison_only_ignores_exact_ties():
    first = {"chunk": "a", "distance": 0.91}
    second = {"chunk": "b", "distance": 0.91}
    last = {"chunk": "c", "distance": 0.92}
    assert ranking_signature([first, second, last]) == ranking_signature([second, first, last])
    assert ranking_signature([first, second, last]) != ranking_signature([first, last])


def test_cross_run_comparison_accepts_duplicate_ties_at_cutoff():
    fixed = dict(dataset_version="v1", dataset_sha256="dataset", fixture_sha256={}, index_config={},
                 index_fingerprint="index", execution={}, verification={})
    a, b = {"chunk": "a", "distance": .9}, {"chunk": "b", "distance": .9}
    case = dict(id="Q", question="Question?", split="held_out", relevance=[], relevant=["a", "b"],
                all_hits=[a, b], by_k={"1": {"quality": metric_at(["a"], {"a", "b"}, 1), "hits": [a]}})
    known = {**fixed, "catalogue": {"a": {"text_sha256": "text"}, "b": {"text_sha256": "text"}},
             "cases": [case]}
    repeat = deepcopy(known)
    repeat["cases"][0]["by_k"]["1"]["hits"] = [b]
    assert compare_runs(known, repeat) == {"rankings_compared": 2, "equivalent_duplicate_ties": [{"case": "Q", "k": "1"}]}
    repeat["cases"][0]["by_k"]["1"]["hits"] = [{**b, "distance": .95}]
    with pytest.raises(ValueError, match="rankings differ"):
        compare_runs(known, repeat)
