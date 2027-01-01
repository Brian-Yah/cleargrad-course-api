from copy import deepcopy
from pathlib import Path

import pytest

from cleargrad_course_api import academic_calendar as calendar
from cleargrad_course_api.io import read_json, sha256_json, write_json


def official(year=115, *, january=4):
    stop = year + 1912
    title = "任課教師送交學生學期總成績截止"
    return {
        "academicYear": year,
        "sourceUrl": f"https://oaa.nsysu.edu.tw/p/406-1003-{388295 + year},r1896.php?Lang=zh-tw",
        "events": [
            {"start": f"{stop - 1}-08-01", "endExclusive": f"{stop - 1}-08-02", "title": "學年開始"},
            {"start": f"{stop}-01-{january:02}", "endExclusive": f"{stop}-01-{january + 1:02}", "title": title},
            {"start": f"{stop}-06-21", "endExclusive": f"{stop}-06-22", "title": title},
            {"start": f"{stop}-07-31", "endExclusive": f"{stop}-08-01", "title": "學年結束"},
        ],
        "gradeDeadlines": {f"{year}1": f"{stop}-01-{january:02}", f"{year}2": f"{stop}-06-21"},
    }


@pytest.fixture
def upstream(monkeypatch):
    documents = {115: official()}

    def discover():
        return {year: data["sourceUrl"] for year, data in documents.items()}

    def fetch(year, page_url):
        assert page_url == documents[year]["sourceUrl"]
        return deepcopy(documents[year])

    monkeypatch.setattr(calendar, "discover_calendars", discover)
    monkeypatch.setattr(calendar, "fetch_calendar", fetch)
    return documents


def files(directory: Path):
    return {file.relative_to(directory): file.read_bytes() for file in directory.rglob("*") if file.is_file()}


def test_refresh_only_changes_on_new_content_and_keeps_reversions(tmp_path, upstream):
    assert calendar.refresh(tmp_path) is True
    before = files(tmp_path)
    assert calendar.refresh(tmp_path) is False
    assert files(tmp_path) == before

    upstream[115] = official(january=6)
    assert calendar.refresh(tmp_path) is True
    assert read_json(tmp_path / "version.json")["years"]["115"]["gradeDeadlines"]["1151"] == "2027-01-06"
    upstream[115] = official()
    assert calendar.refresh(tmp_path) is True

    manifest = read_json(tmp_path / "version.json")
    assert manifest["schemaVersion"] == 1 and manifest["latest"] == 115
    entry = manifest["years"]["115"]
    assert entry["sourceUrl"] == official()["sourceUrl"]
    assert entry["gradeDeadlines"] == official()["gradeDeadlines"]
    assert entry["version"] == 3
    assert [row["version"] for row in entry["history"]] == [1, 2, 3]
    for row, day in zip(entry["history"], [4, 6, 4]):
        value = read_json(tmp_path / "115" / str(row["version"]) / "calendar.json")
        assert value == official(january=day)
        assert row["sha256"] == sha256_json(value)
        assert row["publishedAt"]


def test_event_change_without_deadline_change_still_archives_a_revision(tmp_path, upstream):
    calendar.refresh(tmp_path)
    upstream[115]["events"].insert(1, {
        "title": "校慶運動會", "start": "2026-11-12", "endExclusive": "2026-11-13",
    })
    assert calendar.refresh(tmp_path) is True
    assert read_json(tmp_path / "115/2/calendar.json") == upstream[115]
    assert read_json(tmp_path / "115/1/calendar.json") == official()
    assert calendar.refresh(tmp_path) is False


def test_rollover_keeps_previous_year_and_stages_alongside_courses(tmp_path, upstream):
    archive, output = tmp_path / "archive", tmp_path / "site"
    assert calendar.refresh(archive)
    previous = read_json(archive / "version.json")["years"]["115"]
    upstream.clear()
    upstream[116] = official(116)
    assert calendar.refresh(archive)
    index = read_json(archive / "version.json")
    assert index["latest"] == 116
    assert index["years"]["115"] == previous
    assert index["years"]["116"]["version"] == 1
    assert index["years"]["116"]["gradeDeadlines"] == official(116)["gradeDeadlines"]

    write_json(output / "version.json", {"latest": "1152"})
    calendar.stage(archive, output)
    assert read_json(output / "version.json") == {"latest": "1152"}
    assert files(output / "academic-calendar") == files(archive)
    assert read_json(output / "academic-calendar/115/1/calendar.json") == official()


def test_failed_second_download_cannot_publish_a_partial_refresh(tmp_path, upstream, monkeypatch):
    calendar.refresh(tmp_path)
    before = files(tmp_path)
    upstream.update({115: official(january=7), 116: official(116)})

    def fetch(year, page_url):
        if year == 116:
            raise TimeoutError("OAA did not respond")
        return upstream[year]

    monkeypatch.setattr(calendar, "fetch_calendar", fetch)
    with pytest.raises(TimeoutError):
        calendar.refresh(tmp_path)
    assert files(tmp_path) == before


@pytest.mark.parametrize("problem", ["empty-index", "truncated", "wrong-deadline"])
def test_invalid_upstream_retains_last_known_good(tmp_path, upstream, problem):
    calendar.refresh(tmp_path)
    before = files(tmp_path)
    if problem == "empty-index":
        upstream.clear()
    elif problem == "truncated":
        upstream[115]["events"].pop()  # 25% loss, although both grade deadlines are still there.
    else:
        upstream[115]["gradeDeadlines"]["1151"] = "2027-01-07"
    with pytest.raises(ValueError):
        calendar.refresh(tmp_path)
    assert files(tmp_path) == before


@pytest.mark.parametrize("problem", ["invalid-index", "wrong-summary", "tampered-history"])
def test_refresh_and_staging_reject_corrupt_archives(tmp_path, upstream, problem):
    archive, output = tmp_path / "archive", tmp_path / "site"
    calendar.refresh(archive)
    upstream[115] = official(january=5)
    calendar.refresh(archive)
    path = archive / "version.json"
    if problem == "invalid-index":
        path.write_text("{", encoding="utf-8")
    elif problem == "wrong-summary":
        index = read_json(path)
        index["years"]["115"]["gradeDeadlines"] = official()["gradeDeadlines"]
        write_json(path, index)
    else:
        write_json(archive / "115/1/calendar.json", official(january=6))
    before = files(archive)
    with pytest.raises(ValueError):
        calendar.stage(archive, output)
    assert not (output / "academic-calendar/version.json").exists()
    with pytest.raises(ValueError):
        calendar.refresh(archive)
    assert files(archive) == before
