from copy import deepcopy

import pytest

from eval_threshold import assess, at_threshold, calibrate, compare_collects, load_dataset, score, validate_splits


def question(identifier, family, groups, returned, *, skipped=()):
    def hits(values):
        return [{"chunk": key, "distance": distance, "rank": index}
                for index, (key, distance) in enumerate(values, 1)]
    return {"id": identifier, "family": family, "category": "fixture", "groups": groups,
            "top_four": hits(returned), "all_hits": hits([*returned, *skipped])}


def evidence(partition, rows):
    return {"split": partition, "dataset_version": "fixture", "dataset_sha256": "data",
            "fixture_sha256": {partition: partition}, "index_config": {}, "index_fingerprint": "index",
            "k": 4, "verification": {}, "cases": rows}


def test_threshold_includes_exact_boundary_and_no_threshold_retains_all():
    row = question("A", "a", [["a"]], [("a", .8), ("b", .8000001)])
    assert at_threshold(row, .8)["accepted_chunks"] == ["a"]
    assert at_threshold(row, None)["accepted_chunks"] == ["a", "b"]
    assert at_threshold(row, .7999999)["accepted_chunks"] == []


def test_metrics_distinguish_coverage_from_transport_acceptance():
    rows = [
        question("A", "a", [["a"], ["x"]], [("d", .7), ("a", .8)], skipped=[("x", 1.7)]),
        question("B", "b", [["b"], ["c"]], [("b", .9), ("n", 1), ("c", 1.2)]),
        question("N", "n", [], [("n", .85)]),
    ]
    result = score(rows, .9)
    assert result["chunk_precision"] == result["chunk_recall"] == result["chunk_f1"] == .5
    assert result["chunk_false_rejection"] == pytest.approx(1 / 3)
    assert result["chunk_false_acceptance"] == pytest.approx(2 / 3)
    assert result["question_false_acceptance"] == 1 and result["question_false_rejection"] == 0
    assert result["complete_support"] == 0 and result["any_support"] == 1
    result = score(rows, .8)
    assert result["question_false_acceptance"] == 0 and result["question_false_rejection"] == .5
    assert result["abstention"] == pytest.approx(2 / 3)


def test_fact_group_accepts_alternative_chunk_but_requires_all_facts():
    row = question("A", "a", [["a", "duplicate"], ["b"]], [("duplicate", .8), ("b", .9)])
    assert not at_threshold(row, .8)["complete"]
    assert at_threshold(row, .9)["complete"]
    assert score([row], .9)["chunk_recall"] == pytest.approx(2 / 3)


def test_threshold_is_frozen_from_calibration_and_partitions_cannot_be_crossed():
    rows = [question("A", "a", [["a"]], [("a", .8), ("other", 1)]),
            question("N", "n", [], [("other", .81)])]
    source = evidence("calibration", rows)
    locked = calibrate(source)
    assert locked["calibration_candidate"]["threshold"] == .8
    assert locked["calibration_false_acceptance_drop"] == 1
    held_out = evidence("held_out", rows)
    with pytest.raises(ValueError, match="only the calibration"):
        calibrate(held_out)
    with pytest.raises(ValueError, match="fresh held-out"):
        assess(source, locked)
    with pytest.raises(ValueError, match="dataset_sha256"):
        assess({**held_out, "dataset_sha256": "changed"}, locked)
    with pytest.raises(ValueError, match="independent"):
        assess({**held_out, "fixture_sha256": source["fixture_sha256"]}, locked)
    first = assess(held_out, locked)
    assert first["threshold"] == .8 and first["quantitative_gate"]
    assert first["paired_delta_intervals_95_percent"] == assess(held_out, locked)["paired_delta_intervals_95_percent"]


def test_dataset_uses_disjoint_documents_and_question_families():
    dataset = load_dataset()
    first, second = dataset["splits"].values()
    assert len(first["cases"]) == len(second["cases"]) == 30
    fixture = next(iter(first["fixtures"].values()))
    duplicate = deepcopy(dataset)
    duplicate["splits"]["held_out"]["fixtures"]["renamed.pdf"] = fixture
    with pytest.raises(ValueError, match="partition-exclusive"):
        validate_splits(duplicate)
    duplicate = deepcopy(dataset)
    duplicate["splits"]["held_out"]["cases"][0]["question"] = first["cases"][0]["question"].upper()
    with pytest.raises(ValueError, match="partition-exclusive"):
        validate_splits(duplicate)
    second["cases"][0]["family"] = first["cases"][0]["family"]
    with pytest.raises(ValueError, match="partition-exclusive"):
        validate_splits(dataset)


def test_repeated_collection_must_agree_on_distances_and_fact_groups():
    first = evidence("held_out", [question("A", "a", [["a"]], [("a", .8)])])
    repeat = deepcopy(first)
    assert compare_collects(first, repeat)["rankings_compared"] == 2
    repeat["cases"][0]["top_four"][0]["distance"] += .001
    with pytest.raises(ValueError, match="rankings"):
        compare_collects(first, repeat)
