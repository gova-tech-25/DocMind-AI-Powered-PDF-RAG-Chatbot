"""Local operator interface for registered, offline research benchmarks."""

import argparse
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from app.config import default_session_database
from app.research.benchmark_catalog import PROFILES, ROOT, canonical, dataset_manifest, digest_file, registered_manifest
from app.research.benchmark_eval import METRIC_LIMIT
from app.research.benchmark_store import PACKAGES, BenchmarkStore
from app.research.contract import ExperimentResult
from app.research.store import DATABASE_NAME, ResearchCapacity, open_store

SCRATCH_LIMIT = 128 * 1024 * 1024
SCRATCH_ENTRIES = 2048


def source_hash():
    paths = sorted((*ROOT.joinpath("app").rglob("*.py"), *ROOT.glob("eval_*.py"), ROOT / "research_benchmark.py"))
    if len(paths) > 256:
        raise ValueError("Benchmark source inventory exceeds its limit")
    return hashlib.sha256(canonical({path.relative_to(ROOT).as_posix(): digest_file(path)
                                    for path in paths})).digest()


def git_provenance(declared_sha=None, declared_dirty=None):
    if (declared_sha is None) != (declared_dirty is None):
        raise ValueError("Both declared Git fields are required")
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, env=env,
                                      stderr=subprocess.DEVNULL, timeout=5, text=True).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain=v1", "--untracked-files=normal"],
                                             cwd=ROOT, env=env, stderr=subprocess.DEVNULL, timeout=5))
    except (OSError, subprocess.SubprocessError):
        if declared_sha is None:
            raise ValueError("Git provenance is unavailable. Supply an explicit SHA and dirty state") from None
        return declared_sha, declared_dirty == "true", "declared"
    if declared_sha is not None and (declared_sha != sha or (declared_dirty == "true") != dirty):
        raise ValueError("Declared Git provenance differs from the checkout")
    return sha, dirty, "verified"


def _scratch_size(path):
    size = entries = 0
    for parent, dirs, files in os.walk(path):
        entries += len(dirs) + len(files)
        if entries > SCRATCH_ENTRIES:
            raise ResearchCapacity("Benchmark scratch entry limit reached")
        for name in files:
            try:
                size += (Path(parent) / name).lstat().st_size
            except FileNotFoundError:
                continue
        if size > SCRATCH_LIMIT:
            raise ResearchCapacity("Benchmark scratch byte limit reached")


def execute_worker(profile, timeout):
    with TemporaryDirectory(prefix="docmind-benchmark-") as tmp:
        work = Path(tmp)
        output = work / "aggregates.json"
        inherited = ("HOME", "PATH", "HF_HOME", "HF_HUB_CACHE", "XDG_CACHE_HOME")
        env = {name: os.environ[name] for name in inherited if name in os.environ}
        env.update(PYTHONPATH=str(ROOT), TMPDIR=str(work), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   HF_HUB_DISABLE_TELEMETRY="1", ANONYMIZED_TELEMETRY="false", OMP_NUM_THREADS="2",
                   MKL_NUM_THREADS="2", PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")
        command = [sys.executable, "-m", "app.research.benchmark_eval", profile, str(output)]
        with subprocess.Popen(command, cwd=work, env=env, start_new_session=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            deadline = monotonic() + timeout
            try:
                while True:
                    _scratch_size(work)
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Benchmark deadline expired")
                    try:
                        if process.wait(timeout=min(remaining, 0.2)) != 0:
                            raise RuntimeError("Offline evaluator failed")
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
        _scratch_size(work)
        with output.open("rb") as stream:
            payload = stream.read(METRIC_LIMIT + 1)
        if len(payload) > METRIC_LIMIT:
            raise ResearchCapacity("Benchmark result exceeded its limit")
        items = json.loads(payload)
        if type(items) is not list or not 1 <= len(items) <= 128:
            raise ValueError("Invalid aggregate result set")
        return tuple(ExperimentResult.model_validate(value) for value in items)


def dispatch(args, repository):
    if args.command == "create":
        key = repository.create(args.profile)
        return {"experiment_id": str(key), "dataset": dataset_manifest(args.profile)[0]}
    if args.command == "show":
        row = repository.show(args.run)
        metadata, digest = registered_manifest(row["profile"])
        if digest.hex() == row["dataset_manifest"]:
            row["dataset"] = metadata
        return row
    if args.command == "delete":
        return {"deleted": repository.delete(args.experiment)}
    name, _ = repository.profile(args.experiment)
    run = args.run_id or uuid4()
    sha, dirty, git_source = git_provenance(args.git_commit, args.dirty)
    initial = source_hash()
    if not repository.begin(args.experiment, run, git=sha, dirty=dirty, git_source=git_source,
                            source_hash=initial, python=platform.python_version(), arch=platform.machine(),
                            packages={name: version(name) for name in PACKAGES}):
        return repository.show(run)
    print(json.dumps({"run_id": str(run), "status": "running"}), file=sys.stderr, flush=True)
    try:
        results = execute_worker(name, args.timeout)
        if source_hash() != initial:
            repository.fail(run, "failed", "source_changed")
        else:
            repository.finish(run, results)
    except KeyboardInterrupt:
        repository.fail(run, "cancelled", "operator")
    except TimeoutError:
        repository.fail(run, "failed", "timeout")
    except (ResearchCapacity, sqlite3.Error):
        repository.fail(run, "failed", "storage")
    except Exception:
        repository.fail(run, "failed", "execution")
    return repository.show(run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog")
    commands.add_parser("create").add_argument("profile", choices=PROFILES)
    commands.add_parser("show").add_argument("run", type=UUID)
    commands.add_parser("delete").add_argument("experiment", type=UUID)
    run = commands.add_parser("run")
    run.add_argument("experiment", type=UUID)
    run.add_argument("--run-id", type=UUID, help="Reuse the same submission UUID to retrieve a prior result")
    run.add_argument("--timeout", type=int, default=150)
    run.add_argument("--git-commit")
    run.add_argument("--dirty", choices=("true", "false"))
    args = parser.parse_args()
    if args.command == "catalog":
        print(json.dumps([dataset_manifest(name)[0] for name in PROFILES], indent=2))
        return 0
    if args.command == "run" and not 1 <= args.timeout <= 300:
        parser.error("Use a timeout of 1 through 300 seconds.")
    root = os.environ.get("RESEARCH_METRICS_ROOT")
    if not root:
        parser.error("Set RESEARCH_METRICS_ROOT to an approved private directory.")
    if args.command != "create" and not (Path(root) / DATABASE_NAME).is_file():
        parser.error("Create an experiment before using this command.")
    protected = (Path(os.environ.get("ANONYMOUS_SESSION_DB_PATH", default_session_database())).parent,
                 Path(os.environ.get("ANONYMOUS_PDF_ROOT", "./pdfs")), Path(os.environ.get("UPLOAD_DIR", "./uploads")),
                 Path(os.environ.get("CHROMA_PERSIST_DIR", "./vectorstore")))

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        with open_store(Path(root), protected=protected) as store:
            repository = BenchmarkStore(store)
            repository.recover()
            output = dispatch(args, repository)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        print("Benchmark request failed. Check identifiers, approved assets, provenance and research storage.",
              file=sys.stderr)
        return 1
    print(json.dumps(output, indent=2))
    if args.command == "run":
        return {"complete": 0, "cancelled": 130}.get(output["status"], 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
