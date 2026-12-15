"""Operator-only records sharing the research store's transaction and lease."""

import hashlib
import re
from time import time
from uuid import UUID, uuid4

from app.research.benchmark_catalog import PROFILES, canonical, dataset_manifest, result_keys
from app.research.contract import ExperimentConfig, ExperimentResult, ExperimentRun
from app.research.store import ResearchCapacity, _transaction

PACKAGES = ("chromadb", "pypdf", "torch", "transformers", "sentence-transformers",
            "langchain-huggingface", "langchain-text-splitters", "pydantic")
RUN_LIMIT = 128
EXPERIMENT_LIMIT = 512


def utc_minute():
    return int(time() // 60)


def identifier(value):
    if type(value) is not UUID or value.version != 4:
        raise ValueError("Invalid benchmark identifier")
    return value.bytes


def _config(profile):
    grounded = profile.registry_id == 3
    return ExperimentConfig(stack=1, embedding_revision=1, preprocessing_profile=1,
                            execution_profile=1, generation_profile=1 if grounded else None,
                            chunk_size=1000, chunk_overlap=200, distance="squared_l2", normalized=True,
                            top_k=4, retrieval_profile=1, context_tokens=4096 if grounded else 0,
                            output_reserve=1024 if grounded else 0)


class BenchmarkStore:
    def __init__(self, store):
        self.store = store
        self.db = store._db

    def recover(self):
        # The shared exclusive lease proves no earlier operator still owns a run.
        with _transaction(self.db):
            self.db.execute("UPDATE benchmark_run SET status='interrupted', failure='abandoned', "
                            "finished_minute=max(started_minute,?) WHERE status='running'", (utc_minute(),))

    def create(self, profile_name):
        if profile_name not in PROFILES:
            raise ValueError("Unknown approved benchmark profile")
        _, manifest = dataset_manifest(profile_name)
        key = uuid4()
        self.store._headroom()
        with _transaction(self.db):
            if self.db.execute("SELECT count(*) FROM benchmark_experiment").fetchone()[0] >= EXPERIMENT_LIMIT:
                raise ResearchCapacity("Benchmark experiment capacity is full")
            self.db.execute("INSERT INTO benchmark_experiment VALUES (?,1,?,?,?)",
                            (key.bytes, profile_name, manifest, utc_minute()))
        return key

    def profile(self, experiment):
        row = self.db.execute("SELECT profile,dataset_manifest FROM benchmark_experiment WHERE experiment_id=?",
                              (identifier(experiment),)).fetchone()
        if row is None:
            raise ValueError("Unknown benchmark experiment")
        return row

    def begin(self, experiment, run, *, git, dirty, git_source, source_hash, python, arch, packages):
        experiment_key, run_key = identifier(experiment), identifier(run)
        if (type(dirty) is not bool or type(git) is not str or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", git)
                or git_source not in {"verified", "declared"} or type(source_hash) is not bytes
                or len(source_hash) != 32 or type(python) is not str or not re.fullmatch(r"\d+\.\d+\.\d+", python)
                or arch not in {"x86_64", "aarch64"} or type(packages) is not dict or set(packages) != set(PACKAGES)
                or any(type(value) is not str or not re.fullmatch(r"[0-9][a-zA-Z0-9.+!_-]{0,63}", value)
                       for value in packages.values())):
            raise ValueError("Invalid fixed benchmark provenance")
        current = self.db.execute("SELECT experiment_id,status FROM benchmark_run WHERE id=?", (run_key,)).fetchone()
        if current:
            if current[0] != experiment_key:
                raise ValueError("Run identifier already belongs to another experiment")
            return False
        profile, frozen = self.profile(experiment)
        if dataset_manifest(profile)[1] != frozen:
            raise ValueError("Benchmark dataset manifest has changed")
        self.store._headroom()
        with _transaction(self.db):
            ordinal = self.db.execute("SELECT coalesce(max(ordinal),0)+1 FROM benchmark_run WHERE experiment_id=?",
                                      (experiment_key,)).fetchone()[0]
            if ordinal > RUN_LIMIT:
                raise ResearchCapacity("Experiment run capacity is full")
            self.db.execute("INSERT INTO benchmark_run VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'running',NULL,NULL)",
                            (run_key, experiment_key, ordinal, git, dirty, git_source, source_hash,
                             hashlib.sha256(canonical(packages)).digest(), python, arch, utc_minute()))
            self.db.executemany("INSERT INTO benchmark_package VALUES (?,?,?)",
                                ((run_key, name, value) for name, value in packages.items()))
        return True

    def finish(self, run, results):
        if not results or type(results) is not tuple or any(type(row) is not ExperimentResult for row in results):
            raise ValueError("Completed benchmark requires validated aggregate metrics")
        self.store._headroom()
        with _transaction(self.db):
            row = self.db.execute(
                "SELECT e.profile,e.dataset_manifest,r.ordinal,r.started_minute,r.source_hash,r.status "
                "FROM benchmark_run r JOIN benchmark_experiment e USING(experiment_id) WHERE r.id=?",
                (identifier(run),),
            ).fetchone()
            if row is None or row[-1] != "running":
                raise ValueError("Benchmark run is not active")
            name, expected, ordinal, started, source_hash, _ = row
            keys = {(item.metric, item.split, item.k, item.stratum) for item in results}
            if (keys != result_keys(name) or len(keys) != len(results)
                    or any(item.method != "deterministic" or
                           (item.stratum == 6 and (item.value is not None or item.denominator != 0))
                           for item in results)):
                raise ValueError("Aggregate result set differs from the approved evaluator contract")
            _, manifest = dataset_manifest(name)
            if manifest != expected:
                raise ValueError("Benchmark dataset manifest has changed")
            profile = PROFILES[name]
            payload = [record.model_dump() for record in results]
            record = ExperimentRun(
                dataset_revision=profile.registry_id, labels_revision=1, protocol_revision=profile.registry_id,
                scorer_revision=1, fixture_kind=profile.fixture_kind, code_revision=source_hash,
                manifest_digest=manifest, result_digest=hashlib.sha256(canonical(payload)).digest(),
                utc_minute=started, seed=0, repetition=ordinal, outcome="complete",
            )
            key = self.store._insert_experiment(_config(profile), record, results)
            self.db.execute("UPDATE benchmark_run SET status='complete', result_id=?, "
                            "finished_minute=max(started_minute,?) WHERE id=?", (key.bytes, utc_minute(), run.bytes))

    def fail(self, run, status, reason):
        if status not in {"failed", "cancelled"} or reason not in {"execution", "timeout", "storage",
                                                                   "source_changed", "operator"}:
            raise ValueError("Invalid benchmark failure classification")
        with _transaction(self.db):
            self.db.execute("UPDATE benchmark_run SET status=?, failure=?, finished_minute=max(started_minute,?) "
                            "WHERE id=? AND status='running'", (status, reason, utc_minute(), identifier(run)))

    def show(self, run):
        row = self.db.execute(
            "SELECT e.experiment_id,e.profile,e.version,e.dataset_manifest,r.ordinal,r.git_sha,r.dirty,r.git_source,"
            "r.source_hash,r.environment_hash,r.python_version,r.architecture,r.started_minute,r.finished_minute,"
            "r.status,r.failure,r.result_id FROM benchmark_run r JOIN benchmark_experiment e USING(experiment_id) WHERE r.id=?",
            (identifier(run),),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown benchmark run")
        names = ("experiment_id", "profile", "version", "dataset_manifest", "ordinal", "git_sha", "dirty", "git_source",
                 "source_hash", "environment_hash", "python_version", "architecture", "started_minute",
                 "finished_minute", "status", "failure")
        output = dict(zip(names, row[:-1], strict=True))
        for name in ("dataset_manifest", "source_hash", "environment_hash"):
            output[name] = output[name].hex()
        output["experiment_id"] = str(UUID(bytes=output["experiment_id"]))
        output["run_id"] = str(run)
        output["dirty"] = bool(output["dirty"])
        output["packages"] = dict(self.db.execute("SELECT name,version FROM benchmark_package WHERE run_id=?", (run.bytes,)))
        output["results"] = []
        if row[-1] is not None:
            output["result_digest"] = self.db.execute(
                "SELECT hex(result_digest) FROM experiment_run WHERE run_id=?", (row[-1],)
            ).fetchone()[0].lower()
            columns = ("metric", "split", "k", "stratum", "value", "denominator", "coverage",
                       "interval_low", "interval_high", "method")
            output["results"] = [dict(zip(columns, data, strict=True)) for data in self.db.execute(
                f"SELECT {','.join(columns)} FROM experiment_result WHERE run_id=? ORDER BY metric,split,k,stratum",
                (row[-1],),
            )]
        return output

    def delete(self, experiment):
        key = identifier(experiment)
        with _transaction(self.db):
            linked = self.db.execute("SELECT result_id FROM benchmark_run WHERE experiment_id=? AND result_id IS NOT NULL",
                                     (key,)).fetchall()
            count = self.db.execute("DELETE FROM benchmark_experiment WHERE experiment_id=?", (key,)).rowcount
            for result_id, in linked:
                config_id = self.db.execute("DELETE FROM experiment_run WHERE run_id=? RETURNING config_id",
                                            (result_id,)).fetchone()[0]
                self.db.execute("DELETE FROM experiment_config WHERE config_id=? AND NOT EXISTS "
                                "(SELECT 1 FROM experiment_run WHERE config_id=?)", (config_id, config_id))
        return count != 0
