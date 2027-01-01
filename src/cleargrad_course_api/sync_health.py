"""Check the deployed API and sync workflows. By default, print a read-only report."""

import argparse
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

REPORT = Path("maintenance/sync-health.json")
TITLE = "[ClearGrad] API 同步異常"
REPO = os.environ.get("GITHUB_REPOSITORY", "Brian-Yah/cleargrad-course-api")
OWNER, NAME = REPO.split("/")
BASE = f"https://{OWNER.lower()}.github.io/{NAME}"
NORMAL_ALERT_AFTER = timedelta(hours=24)
HIGH_GRACE = timedelta(minutes=45)


def github(path, *args):
    result = subprocess.run(
        ["gh", "api", f"repos/{REPO}/{path}", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=45,
    )
    return json.loads(result.stdout)


def published(path):
    for attempt in range(3):
        try:
            with urlopen(f"{BASE}/{path}", timeout=15) as response:
                return json.load(response)
        except (OSError, HTTPException, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(3)


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Missing time zone")
    return parsed.astimezone(UTC)


def inspect_sync(now, report):
    workflow = github("actions/workflows/sync.yml")
    report["workflow"] = workflow["state"]
    if workflow["state"] != "active":
        report["problems"].append("課程同步排程已停用，請檢查 sync.yml。")

    cadence = published("cadence.json")
    semester = cadence["currentSemester"]
    if not isinstance(semester, str) or len(semester) != 4 or not semester.isdecimal():
        raise ValueError("Invalid semester")
    mode = cadence["mode"]
    if mode not in ("high", "warm", "quiet"):
        raise ValueError("Invalid cadence")
    policy = cadence["policy"]
    interval = policy[f"{mode}IntervalMinutes"]
    if cadence["lastSource"] != "NSYSUOfficial":
        interval = min(interval, policy["fallbackRetryIntervalMinutes"])
    if not 0 < interval <= 720:
        raise ValueError("Invalid interval")

    # A failed crawl can move nextFullSyncAt forward without refreshing any data.
    success = timestamp(cadence["lastSuccessfulSyncAt"])
    due = timestamp(cadence["nextFullSyncAt"])
    # Refetching the same mirror release is not evidence of fresh enrollment counts.
    fresh_at = success
    if cadence["lastSource"] != "NSYSUOfficial" and cadence.get("lastMirrorSourceAt"):
        fresh_at = min(success, timestamp(cadence["lastMirrorSourceAt"]))
    # The last successful crawl can still say "high" after the selection window ends.
    high_until = cadence.get("highFrequencyUntil")
    in_selection = mode == "high" and (not high_until or now < timestamp(high_until))
    if in_selection:
        deadline = fresh_at + timedelta(minutes=interval) + HIGH_GRACE
    else:
        # A successful mirror sync also counts. Backoff and catch-up never move this clock.
        deadline = success + NORMAL_ALERT_AFTER
    report.update(
        semester=semester,
        source=cadence["lastSource"],
        mode=mode,
        last_success=success.isoformat(),
        fresh_at=fresh_at.isoformat(),
        next_sync=due.isoformat(),
        overdue_minutes=max(0, int((now - due).total_seconds() // 60)),
        deadline=deadline.isoformat(),
    )
    if success > now + timedelta(minutes=5):
        report["problems"].append(f"課程同步時間異常，上次成功時間為 {success.isoformat()}。")
    elif now > deadline:
        report["problems"].append(
            f"選課期間課程資料逾期，最近確認的資料時間為 {fresh_at.isoformat()}。"
            if in_selection
            else f"課程已超過 24 小時未同步成功，上次成功時間為 {success.isoformat()}。"
        )

    manifest = published(f"lkg/{semester}/manifest.json")
    version = published(f"{semester}/version.json")["latest"]
    report.update(
        course_count=manifest["courseCount"],
        snapshot=version,
        validation=manifest["validationStatus"],
    )
    if (
        manifest["semester"] != semester
        or manifest["snapshotId"] != version
        or manifest["courseCount"] <= 0
        or manifest["validationStatus"] != "passed"
    ):
        report["problems"].append("課程快照、課程數或驗證結果異常。")
        return
    # Do not bypass a disabled workflow, a retry backoff, or a future success time.
    report["catch_up"] = workflow["state"] == "active" and success <= due <= now


def check(now):
    report = {"checked_at": now.isoformat(timespec="seconds"), "problems": []}
    try:
        inspect_sync(now, report)
    except (
        OSError,
        HTTPException,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        report["problems"].append(f"無法讀取或驗證同步資料 ({type(exc).__name__})")
    report["status"] = "alert" if report["problems"] else "ok"
    return report


def report_due(now, path):
    if not path.exists():
        return True
    previous = timestamp(json.loads(path.read_text(encoding="utf-8"))["checked_at"])
    return previous > now or now - previous >= timedelta(days=30)


def notify(report):
    # Only manage the bot's own alert. A maintainer's similarly named issue is independent.
    issues = github(
        "issues?state=open&creator=github-actions%5Bbot%5D&per_page=100",
        "--paginate",
        "--slurp",
    )
    alert = next(
        (
            item
            for page in issues
            for item in page
            if item["title"] == TITLE
            and item["user"]["login"] == "github-actions[bot]"
            and "pull_request" not in item
        ),
        None,
    )
    if report["problems"] and not alert:
        body = "\n".join(f"- {problem}" for problem in report["problems"])
        body += f"\n\n[查看最近的健康檢查](https://github.com/{REPO}/actions/workflows/health.yml)"
        github(
            "issues",
            "-f",
            f"title={TITLE}",
            "-f",
            f"body={body}",
            "-f",
            f"assignees[]={OWNER}",
        )
    elif alert and not report["problems"]:
        github(f"issues/{alert['number']}", "--method", "PATCH", "-f", "state=closed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--publish", action="store_true", help="Manage alerts and write report"
    )
    args = parser.parse_args()
    now = datetime.now(UTC)
    report = check(now)
    payload = json.dumps(report, indent=2, ensure_ascii=False)
    print(payload)
    if args.publish:
        if "GITHUB_OUTPUT" in os.environ:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print("catch_up=" + ("true" if report.get("catch_up") else "false"), file=output)
        if report_due(now, REPORT):
            REPORT.parent.mkdir(exist_ok=True)
            REPORT.write_text(payload + "\n", encoding="utf-8")
        notify(report)


if __name__ == "__main__":
    main()
