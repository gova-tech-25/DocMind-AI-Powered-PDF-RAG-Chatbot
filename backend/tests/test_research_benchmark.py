from hashlib import sha256
import shutil
import sqlite3
import sys
from contextlib import closing
from uuid import uuid4

import pytest

from app.research.benchmark_catalog import DENSE, ROOT, dataset_manifest, result_keys
from app.research.benchmark_eval import hydrate_frozen_catalogue, result
from app.research.benchmark_store import PACKAGES, BenchmarkStore
from app.research.schema import APPLICATION_ID, SCHEMA_V2, SCHEMA_VERSION
from app.research.store import DATABASE_NAME, ResearchCapacity, open_store
from eval_threshold import load_dataset, validate_splits
from research_benchmark import dispatch

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Research storage is supported on Linux")
PROVENANCE = dict(git="a" * 40, dirty=True, git_source="verified", source_hash=b"a" * 32,
                  python="3.13.18", arch="x86_64", packages=dict.fromkeys(PACKAGES, "1.2.3"))


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "research"
    path.mkdir(mode=0o700)
    return path


def metrics(profile):
    return tuple(result(metric, split, None if stratum == 6 else 0.5, 0 if stratum == 6 else 12,
                        k=k, stratum=stratum)
                 for metric, split, k, stratum in sorted(result_keys(profile)))


def test_catalog_rejects_any_change_and_retains_split_annotations(tmp_path):
    metadata, manifest = dataset_manifest("dense-r51")
    for name in metadata["hashes"]:
        (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, tmp_path / name)
    assert dataset_manifest("dense-r51", tmp_path)[1] == manifest
    with (tmp_path / DENSE).open("ab") as asset:
        asset.write(b" ")
    with pytest.raises(ValueError, match="integrity"):
        dataset_manifest("dense-r51", tmp_path)
    threshold = load_dataset()
    assert "AI-assisted" in dataset_manifest("threshold-r52")[0]["annotation_provenance"]
    threshold["splits"]["calibration"]["cases"][0]["family"] = threshold["splits"]["held_out"]["cases"][0]["family"]
    with pytest.raises(ValueError, match="partition-exclusive"):
        validate_splits(threshold)


def test_hydration_preserves_frozen_ranks_and_checks_rebuilt_text():
    metadata = dict(dataset_version="fixture-v1", dataset_sha256="fixture", fixture_sha256={},
                    index_config={}, index_fingerprint="pipeline")
    passage = dict(document="fixture", page=1, ordinal=0)
    text = "Approved synthetic fixture passage."
    frozen = {**metadata, "ranking_row_fields": ["chunk", "squared_l2"],
              "case_map": {"Q1": {"relevant": ["passage"], "all_hits": [["passage", 0.5]],
                                 "top_k": {"4": {"hits": [["passage", 0.5]]}}}},
              "catalogue": {"passage": {**passage, "text_sha256": sha256(text.encode()).hexdigest()}}}
    fresh = {**metadata, "catalogue": {"passage": {**passage, "text": text}},
             "cases": [{"id": "Q1", "question": "Synthetic question?", "split": "calibration",
                        "category": "answerable", "relevance": [], "relevant": ["passage"],
                        "all_hits": [{"chunk": "passage", "distance": 0.8}]}]}
    rebuilt = hydrate_frozen_catalogue(frozen, fresh)
    assert rebuilt["cases"][0]["all_hits"] == [{"chunk": "passage", "distance": 0.5}]
    assert rebuilt["catalogue"]["passage"]["text"] == text
    assert "text" not in frozen["catalogue"]["passage"]
    fresh["catalogue"]["passage"]["text"] = "Unexpected fixture passage."
    with pytest.raises(ValueError, match="frozen digest"):
        hydrate_frozen_catalogue(frozen, fresh)


def test_v2_upgrade_preserves_existing_operational_and_experiment_tables(root):
    path = root / DATABASE_NAME
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        path.chmod(0o600)
        for sql in SCHEMA_V2:
            db.execute(sql)
        db.execute("INSERT INTO research_meta VALUES (1,20000)")
        db.execute("INSERT INTO operational_daily_cell VALUES (20000,1,'query.embed_ms','retrieval',4,2)")
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("PRAGMA user_version=2")
    for _ in range(2):
        with open_store(root) as store:
            assert store._db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            assert store._db.execute("SELECT count FROM operational_daily_cell").fetchone() == (2,)
            assert store._db.execute("SELECT count(*) FROM experiment_result").fetchone() == (0,)
            assert BenchmarkStore(store).create("threshold-r52").version == 4


def test_idempotent_submission_independent_repetition_and_deletion(root):
    with open_store(root) as store:
        repo = BenchmarkStore(store)
        exp = repo.create("dense-r51")
        other = repo.create("dense-r51")
        run = uuid4()
        assert repo.begin(exp, run, **PROVENANCE)
        assert not repo.begin(exp, run, **PROVENANCE)
        with pytest.raises(ValueError, match="another experiment"):
            repo.begin(other, run, **PROVENANCE)
        repo.finish(run, metrics("dense-r51"))
        first = repo.show(run)
        assert first["status"] == "complete" and first["ordinal"] == 1
        assert not repo.begin(exp, run, **PROVENANCE)
        with pytest.raises(ValueError, match="not active"):
            repo.finish(run, metrics("dense-r51"))
        repeat = uuid4()
        assert repo.begin(exp, repeat, **PROVENANCE)
        repo.finish(repeat, metrics("dense-r51"))
        second = repo.show(repeat)
        assert second["ordinal"] == 2 and first["result_digest"] == second["result_digest"]
        assert second["run_id"] != first["run_id"] and second["packages"] == PROVENANCE["packages"]
        assert repo.delete(exp) and not repo.delete(exp)
        assert store._db.execute("SELECT count(*) FROM experiment_result").fetchone() == (0,)
        assert store._db.execute("SELECT count(*) FROM experiment_config").fetchone() == (0,)
        assert repo.profile(other)[0] == "dense-r51"


def test_failed_validation_and_interrupted_runs_cannot_publish_metrics(root):
    with open_store(root) as store:
        repo = BenchmarkStore(store)
        exp = repo.create("grounding-r55")
        run = uuid4()
        repo.begin(exp, run, **PROVENANCE)
        with pytest.raises(ValueError, match="approved evaluator"):
            repo.finish(run, metrics("dense-r51"))
        assert repo.show(run)["status"] == "running"
        assert repo.show(run)["results"] == []
    with open_store(root) as store:
        repo = BenchmarkStore(store)
        repo.recover()
        assert repo.show(run)["status"] == "interrupted"
        assert not repo.begin(exp, run, **PROVENANCE)
        retry = uuid4()
        repo.begin(exp, retry, **PROVENANCE)
        repo.finish(retry, metrics("grounding-r55"))
        assert next(row for row in repo.show(retry)["results"] if row["stratum"] == 6)["value"] is None


def test_privacy_and_capacity_fail_closed(root, monkeypatch):
    with open_store(root) as store:
        repo = BenchmarkStore(store)
        with pytest.raises(ValueError, match="approved"):
            repo.create("/private/visitor.pdf")
        experiment = repo.create("threshold-r52")
        run = uuid4()
        with pytest.raises(ValueError, match="fixed benchmark provenance"):
            repo.begin(experiment, run, **{**PROVENANCE, "packages": {"ip": "127.0.0.1"}})
        assert repo.begin(experiment, run, **PROVENANCE)

        def full():
            raise ResearchCapacity("synthetic full database")

        monkeypatch.setattr(store, "_headroom", full)
        with pytest.raises(ResearchCapacity):
            repo.finish(run, metrics("threshold-r52"))
        repo.fail(run, "failed", "storage")
        assert repo.show(run)["failure"] == "storage" and repo.show(run)["results"] == []
        with pytest.raises(ResearchCapacity):
            repo.create("threshold-r52")


@pytest.mark.parametrize(("error", "status", "reason"), [
    (TimeoutError, "failed", "timeout"), (KeyboardInterrupt, "cancelled", "operator"),
    (ValueError, "failed", "execution"),
])
def test_dispatch_records_terminal_status_without_partial_results(root, monkeypatch, error, status, reason):
    import argparse
    import research_benchmark

    def fail(*_args):
        raise error

    monkeypatch.setattr(research_benchmark, "execute_worker", fail)
    monkeypatch.setattr(research_benchmark, "git_provenance", lambda *_: ("a" * 40, True, "verified"))
    with open_store(root) as store:
        repo = BenchmarkStore(store)
        key = repo.create("threshold-r52")
        row = dispatch(argparse.Namespace(command="run", experiment=key, run_id=uuid4(), git_commit=None,
                                          dirty=None, timeout=2), repo)
        assert (row["status"], row["failure"], row["results"]) == (status, reason, [])


def test_storage_unavailable_or_not_opted_in_cli(tmp_path, monkeypatch, capsys):
    import research_benchmark

    monkeypatch.setattr(sys, "argv", ["research_benchmark", "create", "dense-r51"])
    monkeypatch.delenv("RESEARCH_METRICS_ROOT", raising=False)
    with pytest.raises(SystemExit):
        research_benchmark.main()
    monkeypatch.setenv("RESEARCH_METRICS_ROOT", str(tmp_path / "private-storage-path"))
    assert research_benchmark.main() == 1
    assert "private-storage-path" not in capsys.readouterr().err
