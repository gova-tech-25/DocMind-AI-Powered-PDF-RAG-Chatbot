"""Versioned, closed SQLite schema. Static vocabulary only is interpolated."""

from app.research.contract import (
    CONTRACT_VERSION, EXPERIMENT_METRICS, HEALTH_COUNTERS, MAX_DAY, METRICS, bucket_choices,
)

APPLICATION_ID = 0x444D5231
SCHEMA_VERSION = 3
UUID_CHECK = "length({0})=16 AND substr(hex({0}),13,1)='4' AND substr(hex({0}),17,1) IN ('8','9','A','B')"


def sql_strings(values):
    return ",".join("'" + value.replace("'", "''") + "'" for value in values)


def _choices_for(*, validation):
    return " OR ".join(
        f"(metric='{metric}' AND cohort='{cohort}' AND bucket IN "
        f"({','.join(map(str, bucket_choices(metric, cohort, bins)))}))"
        for metric, (cohorts, bins) in METRICS.items() if validation or metric != "query.validation_ms"
        for cohort in cohorts
    )


_choices = _choices_for(validation=True)
_day = f"day INTEGER NOT NULL CHECK(day BETWEEN 0 AND {MAX_DAY})"
_sample_dimensions = f"""contract INTEGER NOT NULL CHECK(contract={CONTRACT_VERSION}),
    metric TEXT NOT NULL, cohort TEXT NOT NULL, bucket INTEGER NOT NULL"""
_registry = "INTEGER NOT NULL CHECK({0} BETWEEN 1 AND 65535)"
_digest = "BLOB NOT NULL CHECK(length({0})=32)"
_count = "INTEGER NOT NULL CHECK(count BETWEEN 1 AND 9223372036854775807)"

SCHEMA_V2 = (
    """CREATE TABLE research_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        current_day INTEGER NOT NULL CHECK(current_day BETWEEN -1 AND 2932896)
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE operational_event (
        event_id BLOB PRIMARY KEY CHECK({UUID_CHECK.format('event_id')}),
        {_day}, {_sample_dimensions},
        CHECK({_choices})
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX operational_event_day ON operational_event(day,event_id)",
    f"""CREATE TABLE operational_daily_cell (
        {_day}, {_sample_dimensions}, count {_count},
        CHECK({_choices}),
        PRIMARY KEY(day,contract,metric,cohort,bucket)
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE delivery_daily_count (
        {_day}, reason TEXT NOT NULL CHECK(reason IN ({sql_strings(HEALTH_COUNTERS)})),
        count {_count}, PRIMARY KEY(day,reason)
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE health_flush_receipt (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), {_day},
        receipt_id BLOB NOT NULL CHECK({UUID_CHECK.format('receipt_id')})
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE experiment_config (
        config_id BLOB PRIMARY KEY CHECK({UUID_CHECK.format('config_id')}),
        stack INTEGER NOT NULL CHECK(stack IN (1,2)),
        embedding_revision {_registry.format('embedding_revision')},
        preprocessing_profile {_registry.format('preprocessing_profile')},
        execution_profile {_registry.format('execution_profile')},
        generation_profile INTEGER CHECK(generation_profile BETWEEN 1 AND 65535),
        chunk_size INTEGER NOT NULL CHECK(chunk_size BETWEEN 1 AND 65535),
        chunk_overlap INTEGER NOT NULL CHECK(chunk_overlap BETWEEN 0 AND chunk_size-1),
        distance TEXT NOT NULL CHECK(distance IN ('squared_l2','cosine','inner_product')),
        normalized INTEGER NOT NULL CHECK(normalized IN (0,1)),
        top_k INTEGER NOT NULL CHECK(top_k BETWEEN 1 AND 100),
        retrieval_profile {_registry.format('retrieval_profile')},
        context_tokens INTEGER NOT NULL CHECK(context_tokens BETWEEN 0 AND 262144),
        output_reserve INTEGER NOT NULL CHECK(output_reserve BETWEEN 0 AND 8192 AND
            (output_reserve=0 OR output_reserve<context_tokens))
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE experiment_run (
        run_id BLOB PRIMARY KEY CHECK({UUID_CHECK.format('run_id')}),
        config_id BLOB NOT NULL REFERENCES experiment_config(config_id),
        dataset_revision {_registry.format('dataset_revision')},
        labels_revision {_registry.format('labels_revision')},
        protocol_revision {_registry.format('protocol_revision')},
        scorer_revision {_registry.format('scorer_revision')},
        fixture_kind TEXT NOT NULL CHECK(fixture_kind IN ('public','synthetic')),
        code_revision {_digest.format('code_revision')},
        manifest_digest {_digest.format('manifest_digest')},
        result_digest {_digest.format('result_digest')},
        utc_minute INTEGER NOT NULL CHECK(utc_minute BETWEEN 0 AND {(MAX_DAY + 1)*1440-1}),
        seed INTEGER NOT NULL CHECK(seed BETWEEN 0 AND 4294967295),
        repetition INTEGER NOT NULL CHECK(repetition BETWEEN 0 AND 65535),
        outcome TEXT NOT NULL CHECK(outcome IN ('complete','failed','cancelled'))
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE experiment_result (
        run_id BLOB NOT NULL REFERENCES experiment_run(run_id) ON DELETE CASCADE,
        metric TEXT NOT NULL CHECK(metric IN ({sql_strings(EXPERIMENT_METRICS)})),
        split {_registry.format('split')},
        k INTEGER NOT NULL CHECK(k BETWEEN 0 AND 100),
        stratum INTEGER NOT NULL CHECK(stratum BETWEEN 0 AND 65535),
        value REAL CHECK(value BETWEEN 0 AND CASE metric WHEN 'retrieval_latency_ms' THEN 1e9 ELSE 1 END),
        denominator INTEGER NOT NULL CHECK(denominator BETWEEN 0 AND 1000000),
        coverage REAL CHECK(coverage BETWEEN 0 AND 1),
        interval_low REAL CHECK(interval_low BETWEEN 0 AND value),
        interval_high REAL CHECK(interval_high BETWEEN value AND CASE metric WHEN 'retrieval_latency_ms' THEN 1e9 ELSE 1 END),
        method TEXT NOT NULL CHECK(method IN ('deterministic','ai_assisted','blind_human','human_review','real_model')),
        CHECK((denominator>0 OR value IS NULL) AND (interval_low IS NULL)=(interval_high IS NULL)
              AND (value IS NOT NULL OR interval_low IS NULL)),
        CHECK((metric IN ('precision_at_k','recall_at_k','hit_rate_at_k','mrr_at_k','ndcg_at_k'))=(k>0)),
        PRIMARY KEY(run_id,metric,split,k,stratum)
    ) STRICT, WITHOUT ROWID""",
)

# Only the live CHECK vocabulary changed. V1 definitions must remain readable
# so the migration can distinguish a known database from an unexpected schema.
SCHEMA_V1 = tuple(statement.replace(_choices, _choices_for(validation=False)) for statement in SCHEMA_V2)

BENCHMARK_SCHEMA = (
    f"""CREATE TABLE benchmark_experiment (
        experiment_id BLOB PRIMARY KEY CHECK({UUID_CHECK.format('experiment_id')}),
        version INTEGER NOT NULL CHECK(version=1),
        profile TEXT NOT NULL CHECK(profile IN ('dense-r51','threshold-r52','grounding-r55')),
        dataset_manifest BLOB NOT NULL CHECK(length(dataset_manifest)=32),
        created_minute INTEGER NOT NULL CHECK(created_minute BETWEEN 0 AND {(MAX_DAY+1)*1440-1})
    ) STRICT, WITHOUT ROWID""",
    f"""CREATE TABLE benchmark_run (
        id BLOB PRIMARY KEY CHECK({UUID_CHECK.format('id')}),
        experiment_id BLOB NOT NULL REFERENCES benchmark_experiment(experiment_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 1 AND 128),
        git_sha TEXT NOT NULL CHECK(length(git_sha) IN (40,64) AND git_sha NOT GLOB '*[^0-9a-f]*'),
        dirty INTEGER NOT NULL CHECK(dirty IN (0,1)),
        git_source TEXT NOT NULL CHECK(git_source IN ('verified','declared')),
        source_hash BLOB NOT NULL CHECK(length(source_hash)=32),
        environment_hash BLOB NOT NULL CHECK(length(environment_hash)=32),
        python_version TEXT NOT NULL CHECK(length(python_version) BETWEEN 5 AND 16 AND
            python_version NOT GLOB '*[^0-9.]*'),
        architecture TEXT NOT NULL CHECK(architecture IN ('x86_64','aarch64')),
        started_minute INTEGER NOT NULL CHECK(started_minute BETWEEN 0 AND {(MAX_DAY+1)*1440-1}),
        finished_minute INTEGER CHECK(finished_minute BETWEEN started_minute AND {(MAX_DAY+1)*1440-1}),
        status TEXT NOT NULL CHECK(status IN ('running','complete','failed','cancelled','interrupted')),
        failure TEXT CHECK(failure IN ('execution','timeout','storage','source_changed','operator','abandoned')),
        result_id BLOB UNIQUE REFERENCES experiment_run(run_id),
        CHECK((status='running')=(finished_minute IS NULL)),
        CHECK((status='complete')=(result_id IS NOT NULL)),
        CHECK((status IN ('running','complete'))=(failure IS NULL)),
        UNIQUE(experiment_id,ordinal)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE benchmark_package (
        run_id BLOB NOT NULL REFERENCES benchmark_run(id) ON DELETE CASCADE,
        name TEXT NOT NULL CHECK(name IN ('chromadb','pypdf','torch','transformers','sentence-transformers',
            'langchain-huggingface','langchain-text-splitters','pydantic')),
        version TEXT NOT NULL CHECK(length(version) BETWEEN 1 AND 64 AND version GLOB '[0-9]*'
            AND version NOT GLOB '*[^0-9a-zA-Z.+!_-]*'),
        PRIMARY KEY(run_id,name)
    ) STRICT, WITHOUT ROWID""",
)
SCHEMA = (*SCHEMA_V2, *BENCHMARK_SCHEMA)
