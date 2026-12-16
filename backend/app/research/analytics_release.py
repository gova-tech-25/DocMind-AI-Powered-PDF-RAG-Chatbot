"""Validate the closed aggregate release at the browser boundary."""

from collections import Counter
from datetime import timedelta

from app.research.benchmark_catalog import PROFILES, SPLITS, result_keys
from app.research.contract import DURATION_EDGES_MS, METRICS
from app.research.dashboard import EPOCH, LATENCIES, MIN_COHORT, TOKEN_EDGES, TOKEN_METHODS, distribution, utc_day
from app.research.dashboard_contract import Range

VOLUMES = {"query_volume", "index_volume", "upload_volume"}
QUERY_RATES = {"query_completion", "query_failure", "query_cancellation"}
RATES = QUERY_RATES | {"generation_abstention", "initial_admission_rejection"}
DISTRIBUTIONS = {
    **{(metric, "all"): ("milliseconds", DURATION_EDGES_MS) for metric in LATENCIES.values()},
    **{(metric, method): ("tokens", TOKEN_EDGES)
       for metric in ("prompt_tokens", "output_tokens") for method in TOKEN_METHODS},
    **{(metric, "all"): ("chunks", tuple(str(i) for i in range(5)))
       for metric in ("retrieved_evidence", "prompt_evidence")},
    ("admission_rejections", "all"): ("operations", METRICS["admission.rejection"][1]),
}


def require(condition):
    if not condition:
        raise ValueError("Invalid analytics release")


def check_count(value, partitions=1):
    require(value is not None and value.upper <= 2**53 - 1)
    if value.lower == 0:
        require(value.upper == 0)
        return
    width = value.upper - value.lower
    require(value.lower >= MIN_COHORT and value.lower % MIN_COHORT == 0
            and MIN_COHORT - 1 <= width <= partitions * (MIN_COHORT - 1)
            and width % (MIN_COHORT - 1) == 0)


def check_keys(items, key, expected):
    require(len(items) == len(expected) and {key(item) for item in items} == expected)


def check_distribution(hist):
    unit, edges = DISTRIBUTIONS[(hist.metric, hist.dimension)]
    require(hist.unit == unit)
    if hist.status != "available":
        require(not hist.bins and all(value is None for value in
                (hist.samples, hist.unavailable_samples, hist.p50, hist.p95)))
        return
    labels = tuple(map(str, edges))
    intervals = [Range(lower=lo, upper=edges[i + 1] if i + 1 < len(edges) else None)
                 for i, lo in enumerate(edges)] if unit in {"milliseconds", "tokens"} else []
    require(tuple(item.label for item in hist.bins) == labels)
    for index, item in enumerate(hist.bins):
        check_count(item.count)
        require(item.bounds == (intervals[index] if intervals else None))
    check_count(hist.unavailable_samples)
    # The lower endpoints reproduce the public buckets. Verify totals and rank
    # ranges against those releases without estimating private observations.
    counts = Counter({i: item.count.lower for i, item in enumerate(hist.bins)})
    counts[-1] = hist.unavailable_samples.lower
    require(hist == distribution(hist.metric, hist.dimension, unit, counts, labels, intervals))


def check_rate(rate):
    if rate.status != "available":
        require(rate.numerator is None and rate.denominator is None and rate.fraction is None)
        return
    check_count(rate.numerator, 5)
    check_count(rate.denominator, 5)
    require(rate.fraction is not None and rate.numerator.lower >= MIN_COHORT)
    lo = rate.denominator.lower - rate.numerator.lower
    hi = rate.denominator.upper - rate.numerator.upper
    require(lo >= MIN_COHORT and hi >= lo)
    require(rate.fraction == Range(lower=rate.numerator.lower / (rate.numerator.lower + hi),
                                    upper=rate.numerator.upper / (rate.numerator.upper + lo)))


def weekly_release(report, window):
    require(report.window == window)
    start, end, cutoff = report.week_start_utc, report.week_end_exclusive_utc, report.aggregation_cutoff_utc
    if start is None:
        require(end is None and cutoff is None and report.storage != "available"
                and not (report.volumes or report.rates or report.distributions))
        return report
    require(end is not None and cutoff is not None and report.storage in {"available", "empty"}
            and start.weekday() == 0 and end - start == timedelta(days=7)
            and cutoff - end == timedelta(days=1) and cutoff <= EPOCH + timedelta(days=utc_day()))
    check_keys(report.volumes, lambda item: item.metric, VOLUMES)
    check_keys(report.rates, lambda item: item.metric, RATES)
    check_keys(report.distributions, lambda item: (item.metric, item.dimension), DISTRIBUTIONS.keys())
    if report.storage == "empty":
        require(all(item.status == "unavailable" for item in (*report.volumes, *report.rates, *report.distributions)))
    query = next(item for item in report.volumes if item.metric == "query_volume")
    for item in report.volumes:
        if item.status == "available":
            check_count(item.samples, 5)
            require(item.samples.lower > 0)
        else:
            require(item.samples is None)
    for item in report.rates:
        check_rate(item)
        if item.metric in QUERY_RATES:
            if query.status != "available":
                require(item.status == query.status)
            elif item.status == "available":
                require(item.denominator == query.samples)
    for hist in report.distributions:
        check_distribution(hist)
    for metric in ("prompt_tokens", "output_tokens"):
        family = [hist.status for hist in report.distributions if hist.metric == metric]
        require("suppressed" not in family or all(status == "suppressed" for status in family))
    return report


def benchmark_release(report):
    require((report.storage == "available") == bool(report.profiles))
    require(len({item.profile for item in report.profiles}) == len(report.profiles))
    splits = {label: number for number, label in SPLITS.items()}
    for item in report.profiles:
        profile = PROFILES[item.profile]
        require(item.evaluator == profile.evaluator and tuple(item.dataset_versions) == profile.versions)
        check_keys(item.metrics, lambda metric: (metric.metric, splits[metric.split], metric.k, metric.stratum),
                   result_keys(item.profile))
        for metric in item.metrics:
            require((metric.value is None) == (metric.status == "unavailable"))
            if metric.metric == "retrieval_latency_ms":
                require(metric.unit == "milliseconds")
            else:
                require(metric.unit == "fraction" and (metric.value is None or metric.value <= 1))
            if metric.stratum == 6:
                require(metric.value is None and metric.denominator == 0 and metric.coverage is None)
    return report
