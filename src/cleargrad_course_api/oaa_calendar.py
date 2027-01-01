"""Read NSYSU's public Chinese iCalendar. Never persist its temporary download link."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import date, timedelta
from http.client import IncompleteRead
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bs4 import BeautifulSoup

_INDEX = "https://oaa.nsysu.edu.tw/p/403-1003-1896-1.php?Lang=zh-tw"
_TITLE = re.compile(r"(\d{3})學年度行事曆中文版ICAL檔(?:\(\d{3}\.\d{1,2}\.\d{1,2}更新\))?", re.I)
_DEADLINE = "任課教師送交學生學期總成績截止"
_MAX_BYTES = 2 * 1024 * 1024


def _official_url(base: str, href: str) -> str:
    url = urljoin(base, href)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "oaa.nsysu.edu.tw" or "\\" in url:
        raise ValueError("Expected an HTTPS URL on the NSYSU OAA origin")
    return url


class _OfficialRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = _official_url(req.full_url, newurl)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _read_once(url: str) -> bytes:
    request = Request(_official_url(_INDEX, url), headers={"User-Agent": "ClearGrad-Calendar/1.0"})
    with build_opener(_OfficialRedirects()).open(request, timeout=20) as response:
        expected = response.headers.get("Content-Length")
        if expected is not None and int(expected) > _MAX_BYTES:
            raise ValueError("Oversized OAA calendar response")
        data = response.read(_MAX_BYTES + 1)
        if response.status != 200 or len(data) > _MAX_BYTES:
            raise ValueError("Invalid OAA calendar response")
        # The OAA server occasionally closes an HTTP 200 response mid-stream.
        # A bounded read() does not raise IncompleteRead on a premature EOF.
        if not data or (expected is not None and len(data) != int(expected)):
            raise IncompleteRead(data)
        if b"BEGIN:VCALENDAR" in data[:32] and not data.rstrip().endswith(b"END:VCALENDAR"):
            raise IncompleteRead(data)
        return data


def _download(url: str, *, refresh_url: Callable[[], str] | None = None) -> bytes:
    truncated = False
    for wait in (1, 3):
        try:
            return _read_once(url)
        except IncompleteRead:
            truncated = True
        except HTTPError as exc:
            if exc.code not in {500, 502, 503, 504}:
                raise
        except (ConnectionError, TimeoutError, URLError):
            pass
        sleep(wait)
    # Resolve the temporary attachment link again, but keep the three-try cap.
    if truncated and refresh_url is not None:
        url = refresh_url()
    return _read_once(url)


def _page(url: str) -> BeautifulSoup:
    return BeautifulSoup(_download(url).decode("utf-8-sig"), "html.parser")


def _compact(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def discover_calendars() -> dict[int, str]:
    """Return only Chinese iCal articles, not PDFs or the English feed."""
    pages: dict[int, str] = {}
    for link in _page(_INDEX).select("a[href]"):
        match = _TITLE.fullmatch(_compact(link.get_text()))
        if not match:
            continue
        year = int(match[1])
        url = _official_url(_INDEX, link["href"])
        if not re.fullmatch(r"/p/406-1003-\d+(?:,r\d+)?\.php", urlsplit(url).path):
            raise ValueError("Unexpected OAA calendar article URL")
        if pages.setdefault(year, url) != url:
            raise ValueError(f"Ambiguous OAA calendar articles for {year}")
    if not pages:
        raise ValueError("No Chinese iCalendar article on the OAA calendar index")
    return pages


def grade_deadlines(year: int, events: list[dict[str, str]]) -> dict[str, str]:
    """Only the regular final-grade submission counts, not exams or corrections."""
    start_year = year + 1911
    deadlines: dict[str, str] = {}
    for event in events:
        if _compact(event["title"]) != _DEADLINE:
            continue
        day = date.fromisoformat(event["start"])
        if event["endExclusive"] != (day + timedelta(days=1)).isoformat():
            raise ValueError("Grade deadline must identify a single day")
        if date(start_year, 12, 1) <= day <= date(start_year + 1, 1, 31):
            term = f"{year}1"
        elif date(start_year + 1, 6, 1) <= day <= date(start_year + 1, 7, 31):
            term = f"{year}2"
        else:
            raise ValueError("Grade deadline outside expected academic terms")
        if deadlines.setdefault(term, day.isoformat()) != day.isoformat():
            raise ValueError(f"Conflicting grade deadlines for {term}")
    if len(deadlines) != 2:
        raise ValueError(f"Missing grade deadline for {year}")
    return deadlines


def _event(fields: dict[str, str]) -> tuple[str, str, str]:
    if set(fields) != {"DTSTART;VALUE=DATE", "DTEND;VALUE=DATE", "SUMMARY"}:
        raise ValueError("Expected complete all-day event")
    start, end = fields["DTSTART;VALUE=DATE"], fields["DTEND;VALUE=DATE"]
    if not all(re.fullmatch(r"[0-9]{8}", day) for day in (start, end)) or start >= end:
        raise ValueError("Invalid all-day event date range")
    title = re.sub(r"\\([nN,;\\])", lambda m: " " if m[1] in "nN" else m[1], fields["SUMMARY"])
    title = " ".join(title.split())
    if not title:
        raise ValueError("Empty iCalendar event title")
    return date.fromisoformat(start).isoformat(), date.fromisoformat(end).isoformat(), title


def _parse_events(raw: bytes, year: int) -> list[dict[str, str]]:
    # Unfold before UTF-8 decoding: a fold can split a multibyte character.
    lines = re.sub(rb"\r?\n[ \t]", b"", raw).decode("utf-8-sig").strip().splitlines()
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        raise ValueError("Missing or truncated iCalendar")
    rows: set[tuple[str, str, str]] = set()
    fields: dict[str, str] | None = None
    alarm = False
    version = False
    for line in lines[1:-1]:
        key, sep, value = line.partition(":")
        if not sep:
            raise ValueError("Malformed iCalendar property")
        if line == "BEGIN:VEVENT" and fields is None:
            fields = {}
        elif line == "END:VEVENT" and fields is not None and not alarm:
            rows.add(_event(fields))
            fields = None
        elif line == "BEGIN:VALARM" and fields is not None and not alarm:
            alarm = True
        elif line == "END:VALARM" and alarm:
            alarm = False
        elif key in {"BEGIN", "END"}:
            raise ValueError("Unexpected iCalendar component")
        elif fields is None:
            if key == "VERSION":
                if version or value != "2.0":
                    raise ValueError("Invalid iCalendar version")
                version = True
        elif not alarm:
            name = key.split(";")[0]
            if name in {"DTSTART", "DTEND", "SUMMARY"}:
                if key in fields:
                    raise ValueError("Duplicate iCalendar event field")
                fields[key] = value
            elif name in {"RRULE", "EXDATE", "RDATE", "RECURRENCE-ID", "DURATION"}:
                raise ValueError("Unsupported recurring or relative event")
            elif name == "STATUS" and value != "CONFIRMED":
                raise ValueError("Calendar contains unconfirmed event")
    if fields is not None or not version or not rows:
        raise ValueError("Incomplete iCalendar")

    # The official feed marks the boundaries of both terms. Do not publish
    # truncated or mixed-year files even when both submission dates survive.
    y = year + 1911
    boundaries = {
        (f"{y}-08-01", "第一學期開始"),
        (f"{y + 1}-01-31", "第一學期結束"),
        (f"{y + 1}-02-01", "第二學期開始"),
        (f"{y + 1}-07-31", "第二學期結束"),
    }
    for start, end, title in rows:
        if start < f"{y}-08-01" or end > f"{y + 1}-08-01":
            raise ValueError("Calendar contains event outside academic year")
        for part in _compact(title).split(","):
            boundaries.discard((start, part))
    if boundaries:
        raise ValueError("Missing academic calendar term boundaries")
    return [
        {"start": start, "endExclusive": end, "title": title}
        for start, end, title in sorted(rows)
    ]


def _attachment_url(year: int, page_url: str) -> str:
    page = _page(_official_url(_INDEX, page_url))
    heading = page.select_one("h2.hdline")
    match = _TITLE.fullmatch(_compact(heading.get_text())) if heading else None
    if not match or int(match[1]) != year:
        raise ValueError(f"Invalid Chinese calendar article for {year}")
    files = {
        _official_url(page_url, link["href"])
        for link in page.select("a[href]")
        if re.fullmatch(rf"{year}學年度行事曆[^/]*\.ics", _compact(link.get_text()), re.I)
    }
    if len(files) != 1:
        raise ValueError(f"Expected one Chinese iCalendar attachment for {year}")
    return files.pop()


def fetch_calendar(year: int, page_url: str) -> dict:
    """Verify the article and attachment match the year before extracting events."""
    url = _attachment_url(year, page_url)
    raw = _download(url, refresh_url=lambda: _attachment_url(year, page_url))
    events = _parse_events(raw, year)
    return {
        "academicYear": year,
        "sourceUrl": page_url,
        "events": events,
        "gradeDeadlines": grade_deadlines(year, events),
    }
