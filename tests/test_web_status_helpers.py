from datetime import UTC, datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from zoneinfo import ZoneInfo

_HELPERS_PATH = Path(__file__).resolve().parent.parent / "web" / "status_helpers.py"
_SPEC = spec_from_file_location("clockwork_web_status_helpers", _HELPERS_PATH)
assert _SPEC is not None and _SPEC.loader is not None
status_helpers = module_from_spec(_SPEC)
_SPEC.loader.exec_module(status_helpers)


def test_build_unit_status_includes_next_run_iso(monkeypatch):
    monkeypatch.setattr(status_helpers, "_local_tzinfo", lambda: ZoneInfo("America/New_York"))

    status = status_helpers.build_unit_status(
        "\n".join(
            [
                "ActiveState=active",
                "UnitFileState=enabled",
                "NextElapseUSecRealtime=Sun 2026-04-12 02:07:29 EDT",
            ]
        )
    )

    assert status["active"] is True
    assert status["enabled"] is True
    assert status["next_run_text"] == "Sun 2026-04-12 02:07:29 EDT"
    assert status["next_run_iso"] == "2026-04-12T02:07:29-04:00"


def test_parse_systemd_timestamp_handles_utc():
    parsed = status_helpers.parse_systemd_timestamp("Thu 2026-04-09 12:00:00 UTC")

    assert parsed is not None
    assert parsed.tzinfo == UTC
    assert parsed.isoformat() == "2026-04-09T12:00:00+00:00"


def test_build_unit_status_ignores_unscheduled_timers():
    status = status_helpers.build_unit_status(
        "\n".join(
            [
                "ActiveState=inactive",
                "UnitFileState=disabled",
                "NextElapseUSecRealtime=n/a",
            ]
        )
    )

    assert status["active"] is False
    assert status["enabled"] is False
    assert status["next_run_text"] == ""
    assert status["next_run_iso"] == ""


def test_build_cron_status_includes_next_run_for_step_schedule():
    status = status_helpers.build_cron_status(
        {"cron": {"expression": "*/15 * * * *", "timezone": "America/New_York"}},
        now=datetime(2026, 4, 24, 11, 7, 30, tzinfo=ZoneInfo("America/New_York")),
    )

    assert status["active"] is None
    assert status["enabled"] is None
    assert status["active_state"] == "cron"
    assert status["enabled_state"] == "cron"
    assert status["next_run_text"] == "Fri 2026-04-24 11:15:00 EDT"
    assert status["next_run_iso"] == "2026-04-24T11:15:00-04:00"


def test_build_cron_status_honors_cron_timezone():
    status = status_helpers.build_cron_status(
        {"cron": {"expression": "0 9 * * *", "timezone": "America/Los_Angeles"}},
        now=datetime(2026, 4, 24, 11, 7, 30, tzinfo=ZoneInfo("America/New_York")),
    )

    assert status["next_run_text"] == "Fri 2026-04-24 09:00:00 PDT"
    assert status["next_run_iso"] == "2026-04-24T09:00:00-07:00"


def test_select_next_run_picks_earliest_job():
    next_run = status_helpers.select_next_run(
        [
            {
                "job_name": "later-job",
                "next_run_iso": "2026-04-12T02:07:29-04:00",
                "next_run_text": "Sun 2026-04-12 02:07:29 EDT",
                "cadence_text": "",
            },
            {
                "job_name": "earlier-job",
                "next_run_iso": "2026-04-09T09:35:00-04:00",
                "next_run_text": "Thu 2026-04-09 09:35:00 EDT",
                "cadence_text": "every 5m",
            },
            {
                "job_name": "unscheduled-job",
                "next_run_iso": "",
                "next_run_text": "",
                "cadence_text": "",
            },
        ]
    )

    assert next_run == {
        "job_name": "earlier-job",
        "next_run_iso": "2026-04-09T09:35:00-04:00",
        "next_run_text": "Thu 2026-04-09 09:35:00 EDT",
        "cadence_text": "every 5m",
    }


def test_build_repo_next_run_candidate_falls_back_to_boot_login_for_user_service_job():
    candidate = status_helpers.build_repo_next_run_candidate(
        {
            "name": "clockwork-web",
            "enabled": True,
            "scope": "user",
            "poll_interval": "30s",
            "timer": None,
            "cron": None,
        },
        {},
    )

    assert candidate == {
        "job_name": "clockwork-web",
        "next_run_iso": "",
        "next_run_text": "boot/login",
        "cadence_text": "every 30s",
    }


def test_build_repo_next_run_candidate_uses_reboot_delay_for_system_interval_timer():
    candidate = status_helpers.build_repo_next_run_candidate(
        {
            "name": "snowbridge-wireguard-endpoint-monitor",
            "enabled": True,
            "scope": "system",
            "cron": {"expression": "*/15 * * * *"},
            "timer": {"kind": "interval", "on_boot_sec": "5m", "on_unit_active_sec": "15m"},
        },
        {},
    )

    assert candidate == {
        "job_name": "snowbridge-wireguard-endpoint-monitor",
        "next_run_iso": "",
        "next_run_text": "reboot (+5m)",
        "cadence_text": "every 15m",
    }


def test_build_repo_next_run_candidate_uses_boot_login_delay_for_user_interval_timer():
    candidate = status_helpers.build_repo_next_run_candidate(
        {
            "name": "archility-daily",
            "enabled": True,
            "scope": "user",
            "poll_interval": "30s",
            "cron": {"expression": "0 2 * * *"},
            "timer": {"kind": "interval", "on_boot_sec": "1m", "on_unit_active_sec": "1d"},
        },
        {},
    )

    assert candidate == {
        "job_name": "archility-daily",
        "next_run_iso": "",
        "next_run_text": "boot/login (+1m)",
        "cadence_text": "every 30s",
    }


def test_job_cadence_text_prefers_explicit_poll_interval():
    cadence = status_helpers.job_cadence_text(
        {"poll_interval": "30s", "timer": {"kind": "interval", "on_unit_active_sec": "15m"}}
    )

    assert cadence == "every 30s"


def test_select_next_run_uses_fallback_when_no_concrete_schedule_exists():
    next_run = status_helpers.select_next_run(
        [
            {
                "job_name": "clockwork-web",
                "next_run_iso": "",
                "next_run_text": "boot/login",
                "cadence_text": "every 30s",
            },
            {
                "job_name": "snowbridge-wireguard-endpoint-monitor",
                "next_run_iso": "",
                "next_run_text": "reboot (+5m)",
                "cadence_text": "every 15m",
            },
        ]
    )

    assert next_run == {
        "job_name": "clockwork-web",
        "next_run_iso": "",
        "next_run_text": "boot/login",
        "cadence_text": "every 30s",
    }


def test_next_cron_occurrence_matches_weekday_or_day_of_month_rule():
    next_run = status_helpers.next_cron_occurrence(
        "0 8 2 * 6",
        timezone_name="America/New_York",
        now=datetime(2026, 4, 1, 9, 0, 0, tzinfo=ZoneInfo("America/New_York")),
    )

    assert next_run is not None
    assert next_run.isoformat() == "2026-04-02T08:00:00-04:00"


def test_local_time_zone_falls_back_to_utc_when_nothing_names_one(monkeypatch):
    class NoZone:
        @staticmethod
        def now():
            return NoZone()

        def astimezone(self):
            return NoZone()

        tzinfo = None

    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(status_helpers, "_timezone_name_from_localtime", lambda: "")
    monkeypatch.setattr(status_helpers, "_timezone_name_from_file", lambda _path: "Not/AZone")
    monkeypatch.setattr(status_helpers, "datetime", NoZone)
    status_helpers._local_tzinfo.cache_clear()
    try:
        assert status_helpers._local_tzinfo() is UTC
    finally:
        status_helpers._local_tzinfo.cache_clear()
