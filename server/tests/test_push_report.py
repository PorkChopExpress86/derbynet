"""Unit tests for `tools/push_report.py` and `tools/push-report.sh` (#830)."""

import subprocess
from pathlib import Path

import pytest

from tools import push_report as pr

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _base_run(
    *,
    mode: str,
    without_events_mb: float,
    events_mb: float,
    total_mb: float,
    streams: int,
    switches: list[dict],
    laptops: list[str] | None = None,
) -> dict:
    return {
        "mode": mode,
        "load_report": {
            "elapsed_s": 120.0,
            "environment": {
                "Date": "2026-12-27T18:00:00-06:00",
                "Machine": "test-host, 16 cores",
                "OS": "Ubuntu",
                "Kernel": "6.8.0",
                "Python": "3.14.0",
                "Django": "5.2.0",
            },
            "endpoints": {
                "poll.coordinator": {"p50_ms": 10.0, "p95_ms": 20.0},
                "poll.kiosk": {"p50_ms": 5.0, "p95_ms": 12.0},
                "poll": {"p50_ms": 6.0, "p95_ms": 15.0},
                "replay.message": {"p50_ms": 7.0, "p95_ms": 16.0},
            },
            "server": {
                "cpu_mean_pct": 12.0,
                "cpu_max_pct": 30.0,
                "events_rss_max_mb": events_mb,
                "without_events_rss_max_mb": without_events_mb,
                "rss_max_mb": total_mb,
            },
            "streams": {"open_peak": streams},
            "totals": {"locked": 0},
            "timer": {
                "finished_sent": 20,
                "finished_ok": 20,
                "finished_recorded": 20,
            },
        },
        "switches": switches,
        "pw_addresses": ["pw-main", "pw-aux1", "pw-aux2"],
        "laptop_addresses": laptops or [],
        "pw_streams_open": 3 if mode == "push" else 0,
    }


def _log_line(method: str, path: str, msec: str) -> str:
    return (
        f'172.18.0.2 - - [27/Dec/2026:12:00:00 -0600] "{method} {path} HTTP/1.1"'
        f' 200 100 "-" "ua" 0.010 {msec}'
    )


def test_parse_nginx_logs_and_match_switch_delays():
    log_text = "\n".join(
        [
            _log_line("GET", "/action.php?query=poll", "1000.000"),
            _log_line("GET", "/kiosk.php?address=pw-main", "1005.250"),
            _log_line("GET", "/kiosk.php?address=pw-aux1", "1005.400"),
            _log_line("GET", "/kiosk.php?address=laptop-1", "1005.600"),
            _log_line("POST", "/action.php", "1010.000"),
        ]
    )
    parsed = pr.parse_nginx_logs(log_text)
    assert parsed.total_requests == 5
    assert parsed.requests_per_sec == 5 / 10.0
    delays = pr.match_switch_delays(
        [{"sent_epoch": 1005.0, "known_since": {}}],
        parsed.kiosk_requests,
        ["pw-main", "pw-aux1", "pw-aux2", "laptop-1"],
    )
    assert delays["pw-main"] == pytest.approx([0.25])
    assert delays["pw-aux1"] == pytest.approx([0.4])
    assert delays["pw-aux2"] == [None]
    assert delays["laptop-1"] == pytest.approx([0.6])

    # A laptop that joins after switch 1 has no entry in switch 1's known_since
    # and must only be measured from switch 2 onward.
    late_delays = pr.match_switch_delays(
        [
            {"sent_epoch": 1000.0, "known_since": {}},
            {"sent_epoch": 1005.0, "known_since": {"laptop-1": 1003.0}},
        ],
        parsed.kiosk_requests,
        ["pw-main", "laptop-1"],
        laptop_addresses={"laptop-1"},
    )
    assert len(late_delays["pw-main"]) == 2
    assert late_delays["laptop-1"] == pytest.approx([0.6])


def test_render_comparison_passes_and_splits_events_memory():
    poll_log = pr.parse_nginx_logs(
        "\n".join(
            [
                _log_line("GET", "/kiosk.php?address=pw-main", "1002.500"),
                _log_line("GET", "/kiosk.php?address=pw-aux1", "1003.000"),
                _log_line("GET", "/kiosk.php?address=pw-aux2", "1003.500"),
            ]
        )
    )
    push_log = pr.parse_nginx_logs(
        "\n".join(
            [
                _log_line("GET", "/kiosk.php?address=pw-main", "2000.200"),
                _log_line("GET", "/kiosk.php?address=pw-aux1", "2000.300"),
                _log_line("GET", "/kiosk.php?address=pw-aux2", "2000.400"),
                _log_line("GET", "/kiosk.php?address=laptop-1", "2000.500"),
            ]
        )
    )
    poll_run = _base_run(
        mode="polling",
        without_events_mb=300.0,
        events_mb=50.0,
        total_mb=350.0,
        streams=0,
        switches=[{"sent_epoch": 1000.0, "known_since": {}}],
    )
    push_run = _base_run(
        mode="push",
        without_events_mb=300.0,
        events_mb=105.0,
        total_mb=405.0,
        streams=10,
        switches=[{"sent_epoch": 2000.0, "known_since": {"laptop-1": 1995.0}}],
        laptops=["laptop-1"],
    )

    md, failures = pr.render_comparison(
        poll_run,
        push_run,
        poll_log,
        push_log,
        image="derbynet:test",
        dev_machine=True,
    )
    assert failures == []
    assert "**PASS**" in md
    assert "all 4 switches under 1.0 s (max 0.500 s)" in md
    assert "dev machine" in md
    assert "| Events gunicorn RSS peak (MB) | 50.0 | 105.0 |" in md
    assert (
        "| Server RSS peak (MB; polling excludes events gunicorn) | 300.0 | 405.0 |"
        in md
    )
    assert "+105.0 MB (within 200 MB)" in md
    assert "| `laptop-1` | not reported (push only) | max 0.500 s, mean 0.500 s |" in md


def test_render_comparison_fails_when_push_switch_exceeds_1s_or_misses():
    poll_log = pr.parse_nginx_logs(
        _log_line("GET", "/kiosk.php?address=pw-main", "1004.000") + "\n"
    )
    push_log = pr.parse_nginx_logs(
        _log_line("GET", "/kiosk.php?address=pw-main", "2001.500") + "\n"
    )
    poll_run = _base_run(
        mode="polling",
        without_events_mb=300.0,
        events_mb=50.0,
        total_mb=350.0,
        streams=0,
        switches=[{"sent_epoch": 1000.0, "known_since": {}}],
    )
    push_run = _base_run(
        mode="push",
        without_events_mb=300.0,
        events_mb=100.0,
        total_mb=400.0,
        streams=0,
        switches=[{"sent_epoch": 2000.0, "known_since": {}}],
    )
    md, failures = pr.render_comparison(
        poll_run,
        push_run,
        poll_log,
        push_log,
        image="derbynet:test",
        dev_machine=False,
    )
    assert "**FAIL**" in md
    assert any("pw-main" in f and "1.500 s" in f for f in failures)
    assert any("pw-aux1" in f and "did not reload" in f for f in failures)


def test_push_report_sh_rejects_non_integer_minutes():
    res = subprocess.run(
        ["bash", str(REPO_ROOT / "server/tools/push-report.sh"), "1.5"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    assert "whole number" in res.stderr
