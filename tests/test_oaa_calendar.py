from datetime import date, timedelta
from http.client import IncompleteRead
from io import BytesIO
from unittest.mock import Mock
from urllib.request import Request

import pytest

from cleargrad_course_api import oaa_calendar as oaa


PAGE = "https://oaa.nsysu.edu.tw/p/406-1003-388410,r1896.php?Lang=zh-tw"
TITLE = "115學年度行事曆中文版ICAL檔(115.12.24更新)"
FILE = "https://oaa.nsysu.edu.tw/app/index.php?Action=downloadfile&file=temporary"
DEADLINE = "任課教師送交學生學期總成績截止"
ARTICLE = (
    f'<h2 class="hdline">{TITLE}</h2>'
    f'<a href="{FILE}">115學年度行事曆-115.12.24更新.ics</a>'
)
EVENTS = [
    ("2026-08-01", "本學年度開始，第一學期開始"),
    ("2027-01-31", "第一學期結束"),
    ("2027-02-01", "第二學期開始"),
    ("2027-07-31", "第二學期結束"),
    ("2027-01-04", DEADLINE),
    ("2027-06-21", DEADLINE),
    ("2027-01-11", "任課教師送交前一學期請假補考成績截止"),
    ("2027-06-26", "系所彙整教師申請更正前一學期考試總成績截止"),
]


def _ics(events=EVENTS):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "X-WR-CALNAME:internal"]
    for i, (day, title) in enumerate(events):
        start = date.fromisoformat(day)
        end = start + timedelta(days=1)
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:ignore-{i}",
            f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
            f"DTEND;VALUE=DATE:{end:%Y%m%d}",
            "STATUS:CONFIRMED",
            f"SUMMARY:{title}",
            "BEGIN:VALARM",
            "SUMMARY:ignore alarm title",
            "END:VALARM",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines).encode()


def test_discover_only_chinese_ical_articles(monkeypatch):
    html = (
        f'<a href="{PAGE}">{TITLE}</a>'
        f'<a href="{PAGE}">{TITLE}</a>'
        f'<a href="/p/406-1003-388411.php">{TITLE.replace("115", "116")}</a>'
        '<a href="/en">115學年度英文行事曆 (ICAL)</a>'
        '<a href="/pdf">115學年度行事曆中文版PDF檔</a>'
    )
    monkeypatch.setattr(oaa, "_download", lambda _: html.encode())
    assert oaa.discover_calendars() == {
        115: PAGE, 116: "https://oaa.nsysu.edu.tw/p/406-1003-388411.php",
    }


def _response(body, headers):
    response = BytesIO(body)
    response.status = 200
    response.headers = headers
    return response


def test_retry_http_200_cut_short_with_or_without_content_length(monkeypatch):
    complete = _ics()
    opener = Mock()
    opener.open.side_effect = [
        _response(complete[:80], {"Content-Length": str(len(complete))}),
        _response(complete[:100], {}),
        _response(complete, {}),
    ]
    waits = []
    monkeypatch.setattr(oaa, "build_opener", lambda _: opener)
    monkeypatch.setattr(oaa, "sleep", waits.append)
    assert oaa._download(FILE) == complete
    assert waits == [1, 3]


def test_exhausted_retries_fail_closed(monkeypatch):
    read = Mock(side_effect=IncompleteRead(b""))
    monkeypatch.setattr(oaa, "_read_once", read)
    monkeypatch.setattr(oaa, "sleep", lambda _: None)
    with pytest.raises(IncompleteRead):
        oaa._download(FILE)
    assert read.call_count == 3


@pytest.mark.parametrize("last", [_ics(), IncompleteRead(b"")])
def test_only_final_retry_uses_revalidated_attachment(monkeypatch, last):
    new_url = FILE + "-new"
    read = Mock(side_effect=[
        ARTICLE.encode(), IncompleteRead(b""), IncompleteRead(b""),
        ARTICLE.replace(FILE, new_url).encode(), last,
    ])
    monkeypatch.setattr(oaa, "_read_once", read)
    monkeypatch.setattr(oaa, "sleep", lambda _: None)
    if isinstance(last, IncompleteRead):
        with pytest.raises(IncompleteRead):
            oaa.fetch_calendar(115, PAGE)
    else:
        assert oaa.fetch_calendar(115, PAGE)["sourceUrl"] == PAGE
    assert [c.args[0] for c in read.call_args_list] == [PAGE, FILE, FILE, PAGE, new_url]


@pytest.mark.parametrize("html", [
    "<html></html>",
    f'<a href="https://example.org/">{TITLE}</a>',
    f'<a href="{PAGE}">{TITLE}</a><a href="/p/406-1003-99.php">{TITLE}</a>',
])
def test_invalid_index_is_not_a_new_calendar(monkeypatch, html):
    monkeypatch.setattr(oaa, "_download", lambda _: html.encode())
    with pytest.raises(ValueError):
        oaa.discover_calendars()


@pytest.mark.parametrize("article", [
    ARTICLE.replace("115學年度行事曆中文版", "114學年度行事曆中文版"),
    ARTICLE.replace("115學年度行事曆-", "114學年度行事曆-"),
    ARTICLE.replace(FILE, "//example.org/feed.ics"),
    ARTICLE + ARTICLE.replace(FILE, "/other.ics"),
])
def test_invalid_article_is_rejected_before_download(monkeypatch, article):
    monkeypatch.setattr(oaa, "_download", {PAGE: article.encode()}.__getitem__)
    with pytest.raises(ValueError):
        oaa.fetch_calendar(115, PAGE)


@pytest.mark.parametrize("target", [
    "https://oaa.nsysu.edu.tw@example.org/file.ics",
    "http://oaa.nsysu.edu.tw/file.ics",
    "https://oaa.nsysu.edu.tw:8080/file.ics",
    "//example.org/file.ics",
])
def test_redirects_must_remain_on_origin(target):
    with pytest.raises(ValueError):
        oaa._OfficialRedirects().redirect_request(Request(PAGE), None, 302, "", {}, target)


def test_fetch_calendar_is_stable_despite_order_duplicates_and_line_folding(monkeypatch):
    files = {PAGE: ARTICLE.encode(), FILE: _ics()}
    monkeypatch.setattr(oaa, "_read_once", files.__getitem__)
    calendar = oaa.fetch_calendar(115, PAGE)
    assert calendar["gradeDeadlines"] == {"1151": "2027-01-04", "1152": "2027-06-21"}
    assert set(calendar) == {"academicYear", "sourceUrl", "events", "gradeDeadlines"}
    assert calendar["sourceUrl"] == PAGE
    assert calendar["academicYear"] == 115
    assert len(calendar["events"]) == len(EVENTS)
    assert calendar["events"][1] == {
        "start": "2027-01-04", "endExclusive": "2027-01-05", "title": DEADLINE,
    }
    assert "ignore" not in str(calendar) and "temporary" not in str(calendar)
    # Fold at a byte boundary inside a UTF-8 character (RFC 5545 §3.1).
    key = DEADLINE.encode()
    files[FILE] = _ics(list(reversed(EVENTS)) + EVENTS).replace(key, key[:4] + b"\r\n " + key[4:])
    assert oaa.fetch_calendar(115, PAGE) == calendar


@pytest.mark.parametrize("raw", [
    b"<html>Server unavailable</html>",
    _ics()[:-10],
    _ics(EVENTS[1:]),  # first boundary missing
    _ics(EVENTS + [("2027-08-01", "wrong year")]),
    _ics().replace(b"20270104", b"20270100"),
    _ics().replace(b"20270105", b"20270104"),
    _ics().replace(b"SUMMARY:", b"SUMMARY:\r\nSUMMARY:", 1),
    _ics().replace(b"STATUS:CONFIRMED", b"STATUS:CANCELLED", 1),
    _ics().replace(b"END:VALARM", b"END:VEVENT", 1),
    _ics().replace(b"BEGIN:VEVENT", b"BEGIN:VEVENT\r\nRRULE:FREQ=WEEKLY", 1),
    _ics().replace(b"DTSTART;VALUE=DATE", b"DTSTART"),
])
def test_reject_incomplete_or_ambiguous_ical(raw):
    with pytest.raises(ValueError):
        oaa._parse_events(raw, 115)


@pytest.mark.parametrize("events", [
    EVENTS[:4] + EVENTS[5:],  # only corrections and make-ups for first semester
    EVENTS[:5],
    EVENTS + [("2027-01-06", DEADLINE)],
    EVENTS + [("2027-04-10", DEADLINE)],
])
def test_never_guess_a_missing_or_conflicting_deadline(events):
    with pytest.raises(ValueError):
        oaa.grade_deadlines(115, oaa._parse_events(_ics(events), 115))


def test_moved_deadlines_and_escaped_summaries():
    events = EVENTS[:4] + [
        ("2026-12-31", DEADLINE), ("2027-07-01", DEADLINE),
        ("2026-09-01", r"Orientation\, day 1\ncontinued"),
    ]
    parsed = oaa._parse_events(_ics(events), 115)
    assert parsed[1]["title"] == "Orientation, day 1 continued"
    assert oaa.grade_deadlines(115, parsed) == {"1151": "2026-12-31", "1152": "2027-07-01"}
