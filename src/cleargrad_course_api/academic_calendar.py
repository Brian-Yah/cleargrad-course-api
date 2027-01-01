"""Versioned, independently refreshed NSYSU calendars for the course API."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from .io import sha256_json, write_json
from .oaa_calendar import discover_calendars, fetch_calendar, grade_deadlines


def _validate_calendar(year: int, data: dict[str, Any]) -> None:
    if not isinstance(data, dict) or set(data) != {"academicYear", "sourceUrl", "events", "gradeDeadlines"}:
        raise ValueError(f"{year}: unexpected calendar fields")
    source = urlsplit(str(data["sourceUrl"]))
    if data["academicYear"] != year or (source.scheme, source.netloc) != ("https", "oaa.nsysu.edu.tw"):
        raise ValueError(f"{year}: unexpected calendar source or year")
    events = data["events"]
    if not isinstance(events, list) or not events:
        raise ValueError(f"{year}: missing events")
    for event in events:
        if (not isinstance(event, dict) or set(event) != {"start", "endExclusive", "title"}
                or not all(isinstance(v, str) and v.strip() for v in event.values())
                or date.fromisoformat(event["start"]) >= date.fromisoformat(event["endExclusive"])):
            raise ValueError(f"{year}: invalid event")
    if grade_deadlines(year, events) != data["gradeDeadlines"]:
        raise ValueError(f"{year}: deadlines do not match calendar events")


def _snapshot(year: int, version: int) -> Path:
    return Path(str(year)) / str(version) / "calendar.json"


def _read_archive(directory: Path) -> tuple[dict, dict[Path, dict]]:
    """Verify every referenced revision before updating the index or staging Pages."""
    index = json.loads((directory / "version.json").read_text(encoding="utf-8"))
    if not isinstance(index, dict) or index.get("schemaVersion") != 1:
        raise ValueError("Invalid calendar schema")
    years = index.get("years")
    if (not isinstance(years, dict) or not years or not all(re.fullmatch(r"[1-9][0-9]{2}", k) for k in years)
            or index.get("latest") != int(max(years))):
        raise ValueError("Invalid academic years")
    snapshots = {}
    for key, entry in years.items():
        year = int(key)
        if not isinstance(entry, dict) or not isinstance(entry.get("history"), list) or not entry["history"]:
            raise ValueError(f"{year}: missing version history")
        for version, record in enumerate(entry["history"], 1):
            path = _snapshot(year, version)
            if not (directory / path).is_file():
                raise ValueError(f"Missing calendar snapshot: {path}")
            data = json.loads((directory / path).read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("version") != version
                    or record.get("sha256") != sha256_json(data)):
                raise ValueError(f"{year}: invalid calendar revision {version}")
            _validate_calendar(year, data)
            snapshots[path] = data
        last = snapshots[_snapshot(year, len(entry["history"]))]
        if (entry.get("version") != len(entry["history"]) or entry.get("sourceUrl") != last["sourceUrl"]
                or entry.get("gradeDeadlines") != last["gradeDeadlines"]):
            raise ValueError(f"{year}: calendar index does not match latest revision")
    return index, snapshots


def refresh(directory: Path) -> bool:
    """Read all sources successfully before writing. The index is the commit point."""
    if directory.exists() and any(directory.iterdir()):
        index, snapshots = _read_archive(directory)
    else:
        index, snapshots = {"schemaVersion": 1, "years": {}}, {}
    years = index["years"]
    sources = discover_calendars()
    if not sources or any(not isinstance(year, int) or not 100 <= year <= 999 for year in sources):
        raise ValueError("No valid academic calendar sources")
    changes = {}
    for year, url in sorted(sources.items()):
        data = fetch_calendar(year, url)
        _validate_calendar(year, data)
        if data["sourceUrl"] != url:
            raise ValueError(f"{year}: mismatched source")
        key = str(year)
        history = years.get(key, {}).get("history", [])
        digest = sha256_json(data)
        if history:
            if history[-1]["sha256"] == digest:
                continue
            previous = snapshots[_snapshot(year, len(history))]
            if len(data["events"]) < 0.8 * len(previous["events"]):
                raise ValueError(f"{year}: event count fell by over 20%; verify the source manually")
        version = len(history) + 1
        path = _snapshot(year, version)
        if (directory / path).exists():
            raise ValueError(f"Refusing to overwrite calendar revision {path}")
        changes[path] = data
        history.append({
            "version": version, "sha256": digest,
            "publishedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        years[key] = {
            "version": version, "sourceUrl": url,
            "gradeDeadlines": data["gradeDeadlines"], "history": history,
        }
    if not changes:
        return False
    index["latest"] = int(max(years))
    for path, data in changes.items():
        write_json(directory / path, data, pretty=True)
    write_json(directory / "version.json", index, pretty=True)
    return True


def stage(directory: Path, output: Path) -> None:
    index, snapshots = _read_archive(directory)
    target = output / "academic-calendar"
    for path, data in snapshots.items():
        write_json(target / path, data, pretty=True)
    write_json(target / "version.json", index, pretty=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "stage", "audit"))
    parser.add_argument("--directory", type=Path, default=Path("data/academic-calendar"))
    parser.add_argument("--output", type=Path, default=Path("site"))
    args = parser.parse_args()
    if args.action == "refresh":
        print("New calendar revision" if refresh(args.directory) else "Calendar unchanged")
    elif args.action == "stage":
        stage(args.directory, args.output)
    index, snapshots = _read_archive(args.directory)
    print(f"Latest school year: {index['latest']}; verified {len(snapshots)} calendar revision(s)")


if __name__ == "__main__":
    main()
