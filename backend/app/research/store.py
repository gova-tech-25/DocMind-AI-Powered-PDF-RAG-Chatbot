"""Single-owner SQLite store for bucketed operational data and approved runs."""

import os
import shutil
import sqlite3
import stat
import sys
from collections import Counter
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import UUID, uuid4

from app.core.resource_admission import private_runtime_lease
from app.research.contract import (
    CONTRACT_VERSION, EXPERIMENT_METRICS, HEALTH_COUNTERS, MAX_DAY,
    ExperimentConfig, ExperimentResult, ExperimentRun, Observation, utc_day,
)
from app.research.schema import APPLICATION_ID, BENCHMARK_SCHEMA, SCHEMA, SCHEMA_V1, SCHEMA_V2, SCHEMA_VERSION

EVENT_DAYS = 30
AGGREGATE_DAYS = 365
BATCH_SIZE = 128
CLEANUP_BATCH = 128
DATABASE_NAME = "research.sqlite3"
MIB = 1024**2
PAGE_SIZE = 4096


class ResearchUnavailable(RuntimeError):
    """Unsafe research configuration or incompatible storage."""


class ResearchCapacity(RuntimeError):
    """The research store reached its configured capacity."""


def _validate_root(root: Path, protected: tuple[Path, ...]) -> None:
    if (sys.platform != "linux" or not root.is_absolute() or root.resolve() != root
            or any("onedrive" in part.lower() for part in root.parts)):
        raise ResearchUnavailable("Use a private local Linux research directory")
    source = Path(__file__).resolve().parents[2]
    protected = (*protected, source, source.parent if (source.parent / ".git").exists() else source)
    for path in protected:
        other = path.resolve()
        if (root.is_relative_to(other) or other.is_relative_to(root)
                or (other.exists() and root.exists() and root.samefile(other))):
            raise ResearchUnavailable("Research storage overlaps another storage root")
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid():
        raise ResearchUnavailable("Research directory must be application-owned with mode 0700")


def _validate_files(root: Path) -> None:
    # A rollback journal left by a process crash is an allowed SQLite recovery input.
    for index, path in enumerate(root.iterdir()):
        if index >= 2 or path.name not in {DATABASE_NAME, DATABASE_NAME + "-journal"}:
            raise ResearchUnavailable("Unexpected file in research directory")
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or info.st_uid != os.getuid()):
            raise ResearchUnavailable("Unsafe research database or journal file")


@contextmanager
def _transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _initialize(db):
    with _transaction(db):
        version = db.execute("PRAGMA user_version").fetchone()[0]
        application = db.execute("PRAGMA application_id").fetchone()[0]
        # UNIQUE constraints generate SQLite-owned indexes with no stored SQL.
        # Their definitions are covered by the owning CREATE TABLE statement.
        actual = {row[0] for row in db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")}
        if version == 0 and application == 0 and not actual:
            for statement in SCHEMA:
                db.execute(statement)
            db.execute("INSERT INTO research_meta VALUES (1,-1)")
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            return
        if version == 1 and application == APPLICATION_ID and actual == set(SCHEMA_V1):
            # Widen only the two affected CHECK constraints in a single transaction.
            db.execute("DROP INDEX operational_event_day")
            for table, statement in (("operational_event", SCHEMA[1]), ("operational_daily_cell", SCHEMA[3])):
                db.execute(f"ALTER TABLE {table} RENAME TO previous_{table}")
                db.execute(statement)
                db.execute(f"INSERT INTO {table} SELECT * FROM previous_{table}")
                db.execute(f"DROP TABLE previous_{table}")
            db.execute(SCHEMA[2])
            version, actual = 2, set(SCHEMA_V2)
        if version == 2 and application == APPLICATION_ID and actual == set(SCHEMA_V2):
            for statement in BENCHMARK_SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        elif (version != SCHEMA_VERSION or application != APPLICATION_ID or actual != set(SCHEMA)
              or db.execute("SELECT count(*) FROM research_meta").fetchone()[0] != 1):
            raise ResearchUnavailable("Unsupported research schema")


@contextmanager
def open_store(root: Path, *, protected=(), max_database_bytes=24 * MIB, minimum_free_bytes=32 * MIB,
               busy_timeout_ms=250, clock=utc_day):
    """Open on the calling thread and keep the private lease until SQLite closes."""
    _validate_root(root, tuple(protected))
    if (type(max_database_bytes) is not int or not 64 * 1024 <= max_database_bytes <= 256 * MIB
            or type(minimum_free_bytes) is not int or minimum_free_bytes < 0
            or type(busy_timeout_ms) is not int or not 1 <= busy_timeout_ms <= 1000):
        raise ResearchUnavailable("Invalid research storage limits")
    with private_runtime_lease(root):
        _validate_files(root)
        path = root / DATABASE_NAME
        if path.exists() and path.stat().st_size > max_database_bytes:
            raise ResearchCapacity("Research database exceeds its page limit")
        # SQLite inherits the mode for its rollback journal.
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        with closing(sqlite3.connect(path, timeout=busy_timeout_ms / 1000, autocommit=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA page_size=4096")
            if (db.execute("PRAGMA journal_mode").fetchone()[0] != "delete"
                    or db.execute("PRAGMA page_size").fetchone()[0] != PAGE_SIZE):
                raise ResearchUnavailable("Unsupported research SQLite storage mode")
            db.execute("PRAGMA synchronous=FULL")
            pages = max_database_bytes // PAGE_SIZE
            if db.execute(f"PRAGMA max_page_count={pages}").fetchone()[0] > pages:
                raise ResearchCapacity("Research database exceeds its page limit")
            if not path.stat().st_size and shutil.disk_usage(root).free < minimum_free_bytes:
                raise ResearchCapacity("Research storage headroom is unavailable")
            _initialize(db)
            yield ResearchStore(db, root, clock, minimum_free_bytes)


class ResearchStore:
    def __init__(self, db, root, clock, minimum_free_bytes):
        self._db = db
        self._root = root
        self._clock = clock
        self._minimum_free_bytes = minimum_free_bytes

    def _headroom(self):
        if shutil.disk_usage(self._root).free < self._minimum_free_bytes:
            raise ResearchCapacity("Research storage headroom is unavailable")

    def _day(self):
        today = self._clock()
        if type(today) is not int or not 0 <= today <= MAX_DAY:
            raise ResearchUnavailable("Research UTC clock is unavailable")
        db = self._db
        previous = db.execute("SELECT current_day FROM research_meta WHERE singleton=1").fetchone()[0]
        if today > previous:
            db.execute("UPDATE research_meta SET current_day=? WHERE singleton=1", (today,))
        return max(today, previous)

    def write(self, observations: tuple[Observation, ...]) -> Counter:
        if type(observations) is not tuple or len(observations) > BATCH_SIZE:
            raise ValueError("Invalid research batch")
        for item in observations:
            if type(item) is not Observation:
                raise ValueError("Invalid research observation")
            item.validate()
        self._headroom()
        counts = Counter()
        db = self._db
        with _transaction(db):
            today = self._day()
            for item in observations:
                if not today - 1 <= item.day <= today:
                    counts["sealed_day" if item.day < today - 1 else "invalid"] += 1
                    continue
                fields = (item.day, CONTRACT_VERSION, item.metric, item.cohort, item.bucket)
                inserted = db.execute(
                    "INSERT INTO operational_event VALUES (?,?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING",
                    (item.event_id.bytes, *fields),
                ).rowcount
                if inserted:
                    db.execute(
                        "INSERT INTO operational_daily_cell VALUES (?,?,?,?,?,1) "
                        "ON CONFLICT(day,contract,metric,cohort,bucket) DO UPDATE SET count=count+1", fields,
                    )
                    counts["committed"] += 1
                else:
                    previous = db.execute(
                        "SELECT day,contract,metric,cohort,bucket FROM operational_event WHERE event_id=?",
                        (item.event_id.bytes,),
                    ).fetchone()
                    counts["duplicate" if previous == fields else "invalid"] += 1
        return counts

    def record_health(self, receipt: UUID, counts: dict[str, int]) -> None:
        """Retry one health snapshot at a time, using the same receipt on ambiguity."""
        if (type(receipt) is not UUID or receipt.version != 4 or type(counts) is not dict
                or len(counts) > len(HEALTH_COUNTERS)
                or any(key not in HEALTH_COUNTERS or type(value) is not int or not 1 <= value <= 2**31-1
                       for key, value in counts.items())):
            raise ValueError("Invalid research health snapshot")
        db = self._db
        with _transaction(db):
            today = self._day()
            saved = db.execute("SELECT receipt_id FROM health_flush_receipt WHERE singleton=1").fetchone()
            if saved == (receipt.bytes,):
                return
            db.executemany(
                "INSERT INTO delivery_daily_count VALUES (?,?,?) ON CONFLICT(day,reason) "
                "DO UPDATE SET count=min(9223372036854775807,count+excluded.count)",
                ((today, key, count) for key, count in counts.items()),
            )
            db.execute(
                "INSERT INTO health_flush_receipt VALUES (1,?,?) ON CONFLICT(singleton) "
                "DO UPDATE SET day=excluded.day, receipt_id=excluded.receipt_id",
                (today, receipt.bytes),
            )

    def prune(self) -> bool:
        """Delete at most one bounded batch per relation; return whether more may remain."""
        db = self._db
        with _transaction(db):
            today = self._day()
            events = db.execute(
                "DELETE FROM operational_event WHERE event_id IN "
                "(SELECT event_id FROM operational_event WHERE day<=? ORDER BY day,event_id LIMIT ?)",
                (today - EVENT_DAYS, CLEANUP_BATCH),
            ).rowcount
            aggregates = db.execute(
                "DELETE FROM operational_daily_cell WHERE (day,contract,metric,cohort,bucket) IN "
                "(SELECT day,contract,metric,cohort,bucket FROM operational_daily_cell WHERE day<=? "
                "ORDER BY day,contract,metric,cohort,bucket LIMIT ?)",
                (today - AGGREGATE_DAYS, CLEANUP_BATCH),
            ).rowcount
            health = db.execute(
                "DELETE FROM delivery_daily_count WHERE (day,reason) IN "
                "(SELECT day,reason FROM delivery_daily_count WHERE day<=? ORDER BY day,reason LIMIT ?)",
                (today - AGGREGATE_DAYS, CLEANUP_BATCH),
            ).rowcount
            db.execute("DELETE FROM health_flush_receipt WHERE day<=?", (today - AGGREGATE_DAYS,))
        return CLEANUP_BATCH in (events, aggregates, health)

    @staticmethod
    def _fields(instance, model):
        if type(instance) is not model:
            raise ValueError("Invalid research experiment record")
        return tuple(model.model_validate(instance.model_dump()).model_dump().values())

    def save_experiment(self, config: ExperimentConfig, run: ExperimentRun,
                        results: tuple[ExperimentResult, ...]) -> UUID:
        """Offline trusted seam for an atomically completed result."""
        self._headroom()
        with _transaction(self._db):
            return self._insert_experiment(config, run, results)

    def _insert_experiment(self, config, run, results):
        if type(results) is not tuple or len(results) > 1024:
            raise ValueError("Invalid research experiment results")
        config_values = self._fields(config, ExperimentConfig)
        run_values = self._fields(run, ExperimentRun)
        result_values = []
        for result in results:
            if type(result) is not ExperimentResult or result.metric not in EXPERIMENT_METRICS:
                raise ValueError("Invalid research experiment metric")
            result_values.append(self._fields(result, ExperimentResult))
        config_id, run_id = uuid4(), uuid4()
        db = self._db
        db.execute("INSERT INTO experiment_config VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (config_id.bytes, *config_values))
        db.execute("INSERT INTO experiment_run VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (run_id.bytes, config_id.bytes, *run_values))
        db.executemany("INSERT INTO experiment_result VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       ((run_id.bytes, *values) for values in result_values))
        return run_id

    def delete_experiment(self, run_id: UUID) -> bool:
        """Operator-only offline deletion. No live API exposes this operation."""
        if type(run_id) is not UUID or run_id.version != 4:
            raise ValueError("Invalid research experiment identifier")
        db = self._db
        with _transaction(db):
            row = db.execute("DELETE FROM experiment_run WHERE run_id=? RETURNING config_id",
                             (run_id.bytes,)).fetchone()
            if row is not None:
                db.execute("DELETE FROM experiment_config WHERE config_id=? AND NOT EXISTS "
                           "(SELECT 1 FROM experiment_run WHERE config_id=?)", (row[0], row[0]))
        return row is not None
