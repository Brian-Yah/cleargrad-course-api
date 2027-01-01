import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from cleargrad_course_api import sync_health as health

NOW = datetime(2026, 12, 10, 8, tzinfo=UTC)


def test_report_interval(tmp_path):
    path = tmp_path / "report.json"
    assert health.report_due(NOW, path)
    path.write_text(json.dumps({"checked_at": NOW.isoformat()}), encoding="utf-8")
    assert not health.report_due(NOW + timedelta(days=30, seconds=-1), path)
    assert health.report_due(NOW + timedelta(days=30), path)


def test_only_manage_one_bot_alert(monkeypatch):
    gh = Mock(return_value=[[]])
    monkeypatch.setattr(health, "github", gh)
    alert = {"problems": ["stale"]}
    health.notify(alert)
    assert gh.call_args.args[0] == "issues"
    assert f"assignees[]={health.OWNER}" in gh.call_args.args
    gh.reset_mock()
    item = {
        "title": health.TITLE,
        "number": 7,
        "user": {"login": "github-actions[bot]"},
    }
    gh.return_value = [[dict(item, user={"login": "person"})], [item]]
    health.notify(alert)
    assert gh.call_count == 1
    health.notify({"problems": []})
    assert gh.call_args.args == ("issues/7", "--method", "PATCH", "-f", "state=closed")


def test_publish_writes_once_and_keeps_checking(monkeypatch, tmp_path):
    report = tmp_path / "maintenance" / "sync-health.json"
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    notify = Mock()
    monkeypatch.setattr(health, "REPORT", report)
    monkeypatch.setattr(health, "notify", notify)
    monkeypatch.setattr(
        health, "inspect_sync", lambda now, data: data.update(course_count=25, catch_up=True)
    )
    monkeypatch.setattr("sys.argv", ["sync_health.py"])
    health.main()
    assert not report.exists()
    assert not output.exists()
    notify.assert_not_called()
    monkeypatch.setattr("sys.argv", ["sync_health.py", "--publish"])
    health.main()
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "ok"
    assert output.read_text().splitlines() == ["catch_up=true"]
    monkeypatch.setattr(health, "inspect_sync", Mock(side_effect=TimeoutError))
    health.main()
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "ok"
    assert notify.call_args.args[0]["status"] == "alert"
    assert output.read_text().splitlines()[-1] == "catch_up=false"


def test_unavailable_endpoint(monkeypatch):
    monkeypatch.setattr(health, "github", Mock(side_effect=TimeoutError))
    assert health.check(NOW)["status"] == "alert"


@pytest.mark.parametrize(
    ("age", "source", "state", "status"),
    [
        (12, "NSYSUOfficial", "active", "ok"),
        (19, "NSYSUOfficial", "active", "ok"),
        (25, "NSYSUOfficial", "active", "alert"),
        (8, "NSYSUCourseAPI", "active", "ok"),
        (25, "NSYSUCourseAPI", "active", "alert"),
        (-1, "NSYSUOfficial", "active", "alert"),
        (1, "NSYSUOfficial", "disabled_inactivity", "alert"),
    ],
)
def test_sync_deadline_ignores_retry_time(monkeypatch, age, source, state, status):
    monkeypatch.setattr(health, "github", lambda path: {"state": state})
    pages = {
        "cadence.json": {
            "currentSemester": "1151",
            "lastSource": source,
            "mode": "quiet",
            "policy": {"quietIntervalMinutes": 720, "fallbackRetryIntervalMinutes": 60},
            "lastSuccessfulSyncAt": (NOW - timedelta(hours=age)).isoformat(),
            "nextFullSyncAt": (NOW + timedelta(hours=1)).isoformat(),
        },
        "1151/version.json": {"latest": "snapshot"},
        "lkg/1151/manifest.json": {
            "semester": "1151",
            "snapshotId": "snapshot",
            "courseCount": 1250,
            "validationStatus": "passed",
        },
    }
    monkeypatch.setattr(health, "published", pages.__getitem__)
    assert health.check(NOW)["status"] == status
    assert not health.check(NOW)["catch_up"]  # Never override a future retry.
    pages["1151/version.json"]["latest"] = "other"
    assert health.check(NOW)["status"] == "alert"


@pytest.mark.parametrize(
    "mode,interval,alert_hours", [("high", 15, 1), ("warm", 120, 24), ("quiet", 720, 24)]
)
def test_catch_up_precedes_freshness_alert(monkeypatch, mode, interval, alert_hours):
    workflow = {"state": "active"}
    monkeypatch.setattr(health, "github", lambda path: workflow)
    due = NOW + timedelta(minutes=interval)
    cadence = {
        "currentSemester": "1152",
        "lastSource": "NSYSUOfficial",
        "mode": mode,
        "policy": {f"{mode}IntervalMinutes": interval, "fallbackRetryIntervalMinutes": 60},
        "lastSuccessfulSyncAt": NOW.isoformat(),
        "nextFullSyncAt": due.isoformat(),
    }
    pages = {
        "cadence.json": cadence,
        "1152/version.json": {"latest": "v1"},
        "lkg/1152/manifest.json": {
            "semester": "1152", "snapshotId": "v1",
            "courseCount": 2748, "validationStatus": "passed",
        },
    }
    monkeypatch.setattr(health, "published", pages.__getitem__)
    assert not health.check(due - timedelta(seconds=1))["catch_up"]
    ready = health.check(due)
    assert ready["status"] == "ok" and ready["catch_up"]
    deadline = NOW + timedelta(hours=alert_hours)
    assert ready["deadline"] == deadline.isoformat()
    assert health.check(deadline)["status"] == "ok"
    late = health.check(deadline + timedelta(seconds=1))
    assert late["status"] == "alert" and late["catch_up"]
    assert late["overdue_minutes"] == alert_hours * 60 - interval

    workflow["state"] = "disabled_manually"
    assert not health.check(due)["catch_up"]
    workflow["state"] = "active"
    cadence.update(lastSource="NSYSUCourseAPI", lastMirrorSourceAt=(NOW - timedelta(days=2)).isoformat())
    stale_mirror = health.check(NOW)
    if mode == "high":
        assert stale_mirror["status"] == "alert"
        cadence["highFrequencyUntil"] = NOW.isoformat()
        assert health.check(NOW)["status"] == "ok"
    else:
        assert stale_mirror["status"] == "ok"
    assert health.check(NOW + timedelta(hours=24))["status"] == "ok"
    assert health.check(NOW + timedelta(hours=24, seconds=1))["status"] == "alert"
    assert not stale_mirror["catch_up"]
    assert stale_mirror["fresh_at"] == cadence["lastMirrorSourceAt"]
    pages["1152/version.json"]["latest"] = "v2"
    assert not health.check(due).get("catch_up")
