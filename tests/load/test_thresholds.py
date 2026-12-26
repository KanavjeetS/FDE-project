"""Unit tests for the pure load-test thresholds module (Phase 9 task 9.5, PLAN D8, G9.7/G9.8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from thresholds import (
    CPU_P95_LIMIT_PCT,
    ERROR_RATE_LIMIT,
    MIN_FREE_RAM_MB,
    P95_READ_LIMIT_MS,
    P95_WRITE_LIMIT_MS,
    RESET_LIMIT_S,
    Check,
    HostSample,
    Limits,
    RequestRow,
    evaluate,
    load_stats_csv,
    main,
    parse_samples_jsonl,
    percentile_nearest_rank,
    request_kind,
)

HEADER = (
    "Type,Name,Request Count,Failure Count,Median Response Time,Average Response Time,"
    "Min Response Time,Max Response Time,Average Content Size,Requests/s,Failures/s,"
    "50%,66%,75%,80%,90%,95%,98%,99%,99.9%,99.99%,99.999%,100%"
)


def _csv_row(kind: str, name: str, count: int, failures: int, p95: int, max_ms: int) -> str:
    # Locust's column order; only Type, Name, counts, Max Response Time (index 7) and 95% (index 16)
    # are read. Everything else is zero-filled to keep the file's real width.
    cells = [kind, name, str(count), str(failures)] + ["0"] * 19
    cells[7] = str(max_ms)
    cells[16] = str(p95)
    return ",".join(cells)


def _stats_text(*rows: str) -> str:
    return "\n".join([HEADER, *rows]) + "\n"


def _row(kind: str, name: str, count: int, failures: int, p95: float, max_ms: float) -> RequestRow:
    return RequestRow(
        kind=kind, name=name, count=count, failures=failures, p95_ms=p95, max_ms=max_ms
    )


def _good_samples() -> list[HostSample]:
    return [
        HostSample(ts=0.0, free_ram_mb=4000.0, oom_killed=(), erp_cpu_pct=40.0),
        HostSample(ts=10.0, free_ram_mb=3900.0, oom_killed=(), erp_cpu_pct=55.0),
        HostSample(ts=20.0, free_ram_mb=3800.0, oom_killed=(), erp_cpu_pct=60.0),
    ]


def _good_rows() -> tuple[RequestRow, list[RequestRow]]:
    aggregated = _row("", "Aggregated", 901, 2, 900.0, 4000.0)
    endpoints = [
        _row("GET", "/api/resource/Purchase Invoice", 500, 0, 800.0, 1500.0),
        _row("GET", "/api/resource/Purchase Order/[name]", 300, 1, 1200.0, 1900.0),
        _row("POST", "/api/resource/Purchase Invoice/[name] block", 100, 1, 3000.0, 4200.0),
        _row("RESET", "reset_learner learner1", 1, 0, 329000.0, 329000.0),
    ]
    return aggregated, endpoints


def _check(verdict_checks: tuple[Check, ...], name: str) -> Check:
    for check in verdict_checks:
        if check.name == name:
            return check
    raise AssertionError(f"no check named {name}")


# ---- constants pin the plan's thresholds -------------------------------------------------------


def test_plan_thresholds_are_pinned() -> None:
    assert P95_READ_LIMIT_MS == 2000.0
    assert P95_WRITE_LIMIT_MS == 5000.0
    assert ERROR_RATE_LIMIT == 0.01
    assert MIN_FREE_RAM_MB == 1024.0
    assert CPU_P95_LIMIT_PCT == 85.0
    assert RESET_LIMIT_S == 600.0


# ---- request classification ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "expected"),
    [("GET", "read"), ("HEAD", "read"), ("POST", "write"), ("PUT", "write"), ("DELETE", "write")],
)
def test_request_kind_maps_http_methods(method: str, expected: str) -> None:
    assert request_kind(method) == expected


def test_request_kind_reset_and_unknown_methods() -> None:
    assert request_kind("RESET") == "reset"
    # An unknown method is treated as a write: the conservative choice for a latency gate.
    assert request_kind("PROPFIND") == "write"


# ---- percentile ----------------------------------------------------------------------------------


def test_percentile_nearest_rank() -> None:
    values = [float(v) for v in range(1, 21)]  # 1..20
    assert percentile_nearest_rank(values, 95) == 19.0
    assert percentile_nearest_rank([7.0], 95) == 7.0


def test_percentile_rejects_empty_input() -> None:
    with pytest.raises(ValueError, match="no values"):
        percentile_nearest_rank([], 95)


# ---- Locust stats CSV parsing --------------------------------------------------------------------


def test_load_stats_csv_splits_aggregated_from_endpoints() -> None:
    text = _stats_text(
        _csv_row("GET", "/api/resource/Purchase Invoice", 10, 0, 800, 1500),
        _csv_row("POST", "block", 2, 1, 3000, 4200),
        _csv_row("", "Aggregated", 12, 1, 900, 4200),
    )
    aggregated, endpoints = load_stats_csv(text)
    assert aggregated is not None
    assert aggregated.name == "Aggregated"
    assert aggregated.count == 12
    assert aggregated.failures == 1
    assert [e.kind for e in endpoints] == ["GET", "POST"]
    assert endpoints[1].p95_ms == 3000.0
    assert endpoints[1].max_ms == 4200.0


def test_load_stats_csv_skips_zero_count_rows() -> None:
    text = _stats_text(
        _csv_row("GET", "never called", 0, 0, 0, 0),
        _csv_row("GET", "called", 4, 0, 100, 200),
    )
    _, endpoints = load_stats_csv(text)
    assert [e.name for e in endpoints] == ["called"]


def test_load_stats_csv_rejects_missing_columns() -> None:
    with pytest.raises(ValueError, match="missing columns"):
        load_stats_csv("Type,Name\nGET,x\n")


def test_load_stats_csv_empty_body_has_no_aggregate() -> None:
    aggregated, endpoints = load_stats_csv(_stats_text())
    assert aggregated is None
    assert endpoints == []


# ---- host samples JSONL --------------------------------------------------------------------------


def test_parse_samples_jsonl_reads_each_line() -> None:
    text = "\n".join(
        [
            json.dumps({"ts": 1.0, "free_ram_mb": 2048.5, "oom_killed": [], "erp_cpu_pct": 12.0}),
            json.dumps(
                {"ts": 2.0, "free_ram_mb": 900, "oom_killed": ["ct-x"], "erp_cpu_pct": None}
            ),
            "",
        ]
    )
    samples = parse_samples_jsonl(text)
    assert samples[0] == HostSample(ts=1.0, free_ram_mb=2048.5, oom_killed=(), erp_cpu_pct=12.0)
    assert samples[1].oom_killed == ("ct-x",)
    assert samples[1].erp_cpu_pct is None


def test_parse_samples_jsonl_rejects_missing_key() -> None:
    with pytest.raises(ValueError, match="free_ram_mb"):
        parse_samples_jsonl(json.dumps({"ts": 1.0}))


# ---- evaluate: the G9.7 / G9.8 gates -------------------------------------------------------------


def test_good_run_passes_all_checks() -> None:
    aggregated, endpoints = _good_rows()
    verdict = evaluate(aggregated, endpoints, _good_samples())
    assert verdict.passed is True
    assert all(check.passed for check in verdict.checks)


def test_read_p95_is_the_worst_read_endpoint() -> None:
    aggregated, endpoints = _good_rows()
    endpoints.append(_row("GET", "slow report", 5, 0, 2000.0, 2100.0))
    verdict = evaluate(aggregated, endpoints, _good_samples())
    check = _check(verdict.checks, "p95_read_ms")
    assert check.value == 2000.0
    assert check.passed is False  # the limit is strict: 2000 ms is not below 2 s


def test_write_p95_limit_is_strict() -> None:
    aggregated, endpoints = _good_rows()
    endpoints[2] = _row("POST", "hold", 100, 0, 4999.0, 5000.0)
    assert _check(evaluate(aggregated, endpoints, _good_samples()).checks, "p95_write_ms").passed
    endpoints[2] = _row("POST", "hold", 100, 0, 5000.0, 5000.0)
    assert not _check(
        evaluate(aggregated, endpoints, _good_samples()).checks, "p95_write_ms"
    ).passed


def test_error_rate_below_one_percent_passes_and_one_percent_fails() -> None:
    _, endpoints = _good_rows()
    below = _row("", "Aggregated", 1000, 9, 900.0, 4000.0)
    assert _check(evaluate(below, endpoints, _good_samples()).checks, "error_rate").passed
    at_limit = _row("", "Aggregated", 1000, 10, 900.0, 4000.0)
    assert not _check(evaluate(at_limit, endpoints, _good_samples()).checks, "error_rate").passed


def test_free_ram_must_stay_above_one_gib_throughout() -> None:
    aggregated, endpoints = _good_rows()
    samples = _good_samples()
    samples.append(HostSample(ts=30.0, free_ram_mb=1024.0, oom_killed=(), erp_cpu_pct=50.0))
    check = _check(evaluate(aggregated, endpoints, samples).checks, "free_ram_min_mb")
    assert check.passed is False
    assert check.value == 1024.0


def test_any_oom_kill_fails_the_run() -> None:
    aggregated, endpoints = _good_rows()
    samples = _good_samples()
    samples.append(HostSample(ts=40.0, free_ram_mb=3000.0, oom_killed=("ct-learner-2",)))
    check = _check(evaluate(aggregated, endpoints, samples).checks, "no_oom_kills")
    assert check.passed is False
    assert check.value == 1


def test_no_host_samples_is_a_failure() -> None:
    aggregated, endpoints = _good_rows()
    verdict = evaluate(aggregated, endpoints, [])
    assert verdict.passed is False
    assert _check(verdict.checks, "host_samples_present").passed is False


def test_missing_write_requests_fail_the_write_gate() -> None:
    aggregated, endpoints = _good_rows()
    reads_only = [e for e in endpoints if e.kind == "GET"]
    check = _check(evaluate(aggregated, reads_only, _good_samples()).checks, "p95_write_ms")
    assert check.passed is False


def test_cpu_gate_only_when_requested() -> None:
    aggregated, endpoints = _good_rows()
    verdict = evaluate(aggregated, endpoints, _good_samples())
    names = [c.name for c in verdict.checks]
    assert "erp_cpu_p95_pct" not in names


def test_cpu_p95_gate_for_thirty_site_run() -> None:
    aggregated, endpoints = _good_rows()
    samples = [
        HostSample(ts=float(i), free_ram_mb=3000.0, oom_killed=(), erp_cpu_pct=float(i))
        for i in range(1, 21)  # 1..20 %: nearest-rank p95 is 19
    ]
    passing = evaluate(aggregated, endpoints, samples, cpu_limit_pct=85.0)
    cpu = _check(passing.checks, "erp_cpu_p95_pct")
    assert cpu.value == 19.0
    assert cpu.passed is True

    hot = [
        HostSample(ts=float(i), free_ram_mb=3000.0, oom_killed=(), erp_cpu_pct=90.0)
        for i in range(5)
    ]
    assert (
        _check(
            evaluate(aggregated, endpoints, hot, cpu_limit_pct=85.0).checks, "erp_cpu_p95_pct"
        ).passed
        is False
    )


def test_cpu_gate_fails_without_cpu_samples() -> None:
    aggregated, endpoints = _good_rows()
    samples = [HostSample(ts=0.0, free_ram_mb=3000.0, oom_killed=(), erp_cpu_pct=None)]
    check = _check(
        evaluate(aggregated, endpoints, samples, cpu_limit_pct=85.0).checks, "erp_cpu_p95_pct"
    )
    assert check.passed is False


def test_reset_burst_must_finish_under_ten_minutes_each() -> None:
    aggregated, endpoints = _good_rows()
    assert _check(evaluate(aggregated, endpoints, _good_samples()).checks, "reset_max_s").passed
    endpoints[3] = _row("RESET", "reset_learner learner2", 1, 0, 600000.0, 600000.0)
    assert not _check(evaluate(aggregated, endpoints, _good_samples()).checks, "reset_max_s").passed


def test_reset_check_absent_when_no_reset_rows() -> None:
    aggregated, endpoints = _good_rows()
    no_resets = [e for e in endpoints if e.kind != "RESET"]
    names = [c.name for c in evaluate(aggregated, no_resets, _good_samples()).checks]
    assert "reset_max_s" not in names


def test_custom_limits_are_honoured() -> None:
    aggregated, endpoints = _good_rows()
    strict = Limits(p95_read_ms=1000.0)
    verdict = evaluate(aggregated, endpoints, _good_samples(), limits=strict)
    assert _check(verdict.checks, "p95_read_ms").passed is False


def test_no_requests_fails_the_run() -> None:
    _, endpoints = _good_rows()
    empty = _row("", "Aggregated", 0, 0, 0.0, 0.0)
    verdict = evaluate(empty, endpoints, _good_samples())
    assert verdict.passed is False
    assert _check(verdict.checks, "requests_recorded").passed is False


def test_missing_aggregate_row_fails_the_run() -> None:
    _, endpoints = _good_rows()
    verdict = evaluate(None, endpoints, _good_samples())
    assert verdict.passed is False


# ---- CLI -----------------------------------------------------------------------------------------


def _write_fixture(tmp_path: Path, *, failing: bool) -> tuple[Path, Path]:
    p95 = 2500 if failing else 900
    stats = tmp_path / "run_stats.csv"
    stats.write_text(
        _stats_text(
            _csv_row("GET", "/api/resource/Purchase Invoice", 500, 0, p95, p95),
            _csv_row("POST", "hold", 50, 0, 3000, 3000),
            _csv_row("", "Aggregated", 550, 0, p95, p95),
        ),
        encoding="utf-8",
    )
    samples = tmp_path / "samples.jsonl"
    samples.write_text(
        "\n".join(
            json.dumps(s)
            for s in [
                {"ts": 1.0, "free_ram_mb": 3000.0, "oom_killed": [], "erp_cpu_pct": 30.0},
            ]
        ),
        encoding="utf-8",
    )
    return stats, samples


def test_cli_writes_passing_evidence(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    stats, samples = _write_fixture(tmp_path, failing=False)
    out = tmp_path / "G9.7.json"
    code = main(
        ["--stats", str(stats), "--samples", str(samples), "--out", str(out), "--scale", "5 sites"]
    )
    assert code == 0
    evidence = json.loads(out.read_text(encoding="utf-8"))
    assert evidence["passed"] is True
    assert evidence["scale"] == "5 sites"
    assert "PASS" in capsys.readouterr().out


def test_cli_exit_one_on_failing_run(tmp_path: Path) -> None:
    stats, samples = _write_fixture(tmp_path, failing=True)
    out = tmp_path / "G9.7.json"
    code = main(["--stats", str(stats), "--samples", str(samples), "--out", str(out)])
    assert code == 1
    assert json.loads(out.read_text(encoding="utf-8"))["passed"] is False


def test_cli_exit_two_on_missing_input(tmp_path: Path) -> None:
    code = main(["--stats", str(tmp_path / "nope.csv"), "--samples", str(tmp_path / "nope.jsonl")])
    assert code == 2


def test_cli_cpu_limit_flag_adds_cpu_check(tmp_path: Path) -> None:
    stats, samples = _write_fixture(tmp_path, failing=False)
    out = tmp_path / "G9.8.json"
    code = main(
        [
            "--stats",
            str(stats),
            "--samples",
            str(samples),
            "--out",
            str(out),
            "--cpu-p95-limit",
            "85",
        ]
    )
    assert code == 0
    names = [c["name"] for c in json.loads(out.read_text(encoding="utf-8"))["checks"]]
    assert "erp_cpu_p95_pct" in names


@pytest.mark.parametrize(
    ("column", "bad"),
    [
        ("Request Count", "-2"),
        ("Request Count", "3.7"),
        ("Failure Count", "11"),
        ("95%", ""),
        ("95%", "nan"),
        ("95%", "-0.1"),
        ("Max Response Time", "inf"),
    ],
)
def test_invalid_observations_cannot_pass(column: str, bad: str) -> None:
    row = _csv_row("GET", "example", 10, 0, 1, 2).split(",")
    row[HEADER.split(",").index(column)] = bad
    with pytest.raises(ValueError):
        load_stats_csv(_stats_text(",".join(row)))


def test_duplicate_aggregate_is_not_last_write_wins() -> None:
    row = _csv_row("", "Aggregated", 20, 0, 1, 2)
    with pytest.raises(ValueError, match="duplicate"):
        load_stats_csv(_stats_text(row, row))


@pytest.mark.parametrize(
    "sample",
    [
        {"ts": 1, "free_ram_mb": 3500},
        {"ts": 1, "free_ram_mb": "Inf", "oom_killed": []},
        {"ts": 1, "free_ram_mb": 3500, "oom_killed": "none"},
        [],
    ],
)
def test_invalid_samples_are_not_clean_observations(sample: object) -> None:
    with pytest.raises(ValueError):
        parse_samples_jsonl(json.dumps(sample))


def test_aggregate_cannot_disguise_endpoint_failures() -> None:
    summary = _row("", "Aggregated", 20, 0, 1, 2)
    endpoints = [_row("GET", "read", 10, 5, 1, 2), _row("POST", "write", 10, 0, 1, 2)]
    result = evaluate(summary, endpoints, _good_samples())
    assert not result.passed
    assert not _check(result.checks, "aggregate_matches_endpoints").passed


def test_rejected_rerun_cannot_leave_old_passing_output(tmp_path: Path) -> None:
    stats, samples = _write_fixture(tmp_path, failing=False)
    out = tmp_path / "report.json"
    args = ["--stats", str(stats), "--samples", str(samples), "--out", str(out)]
    assert main(args) == 0
    valid = json.loads(out.read_bytes())
    assert valid["schema_version"] == 2
    assert len(valid["input_sha256"]["stats_csv"]) == 64
    samples.write_text("{}", encoding="utf8")
    assert main(args) == 2
    invalid = json.loads(out.read_bytes())
    assert invalid["status"] == "invalid_input" and not invalid["passed"]
    assert (
        invalid["input_sha256"]["host_samples_jsonl"] != valid["input_sha256"]["host_samples_jsonl"]
    )


def test_cannot_overwrite_raw_observations(tmp_path: Path) -> None:
    stats, samples = _write_fixture(tmp_path, failing=False)
    before = stats.read_bytes()
    assert main(["--stats", str(stats), "--samples", str(samples), "--out", str(stats)]) == 2
    assert stats.read_bytes() == before


def test_required_cpu_data_cannot_omit_middle_observation() -> None:
    summary, requests = _good_rows()
    samples = [*_good_samples(), HostSample(ts=30.0, free_ram_mb=3900)]
    verdict = evaluate(summary, requests, samples, cpu_limit_pct=85)
    assert not _check(verdict.checks, "erp_cpu_p95_pct").passed
