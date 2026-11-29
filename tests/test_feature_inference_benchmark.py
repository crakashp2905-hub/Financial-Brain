import pytest

from scripts.benchmark_feature_inference import run_benchmark


def test_benchmark_reports_repeatable_synthetic_workload_metrics():
    report = run_benchmark(instrument_count=5, minute_count=30, warmups=0, repeats=1)
    assert report["schema"] == "fb.feature-inference-benchmark.v1"
    assert report["measurement_type"] == "SYNTHETIC_DETERMINISTIC_MICROBENCHMARK"
    assert report["dataset"]["input_event_count"] == 150
    assert report["dataset"]["emitted_bar_count"] == 195
    assert report["execution"]["median_elapsed_seconds"] > 0
    assert report["execution"]["peak_traced_memory_bytes"] > 0
    assert report["limitations"]


@pytest.mark.parametrize("kwargs", [
    {"instrument_count": 4, "minute_count": 30},
    {"instrument_count": 5, "minute_count": 376},
    {"instrument_count": 5, "minute_count": 30, "repeats": 0},
    {"instrument_count": 5, "minute_count": 30, "warmups": -1},
])
def test_benchmark_rejects_invalid_dimensions(kwargs):
    with pytest.raises(ValueError):
        run_benchmark(**kwargs)
