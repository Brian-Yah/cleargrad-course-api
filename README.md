# ClearGrad Course API

A validated, versioned, static course-data API for ClearGrad. It keeps the
existing `NSYSUCourseAPI` row contract and URL layout so ClearGrad can switch
sources without rewriting its course parser.

> 感謝國立中山大學提供課程資料。

This project is an independent publication and validation pipeline. Its primary
collector uses an adaptive quiet/warm/high cadence, limits official-site
concurrency to two requests, cross-checks structure and continuity, and
publishes only snapshots that pass all safety gates.
[NSYSUCourseAPI](https://github.com/NSYSU-OpenDev/NSYSUCourseAPI) remains a
fallback source, not the primary data feed.

## Sync health

`API sync health` is scheduled at minutes 14 and 44, between the primary
sync checks. If a sync is due and the published snapshot is consistent, the
monitor calls the same sync workflow. It takes the same Pages lock and checks
the live deadline again before crawling. Manual health checks only request
this recovery when `catch_up` is selected. A disabled sync stays disabled.

In warm and quiet modes, the monitor alerts only when more than 24 hours have
elapsed since the last successful sync, including a validated mirror sync.
Late runs still catch up as soon as they are due. Retries never reset the clock.
During selection, the 15-minute target and 45-minute grace period remain in
effect. This one-hour freshness check uses the older of the last success and
the mirror release time when available.

Disabled workflows, invalid timestamps, unreadable APIs and invalid snapshots
still trigger an alert at the next check regardless of these time limits.
The monitor opens one GitHub issue assigned to the repository owner and closes
it when the checks pass.

The first check and subsequent checks at least 30 days apart commit a snapshot
to `maintenance/sync-health.json` on the default branch. For a read-only check
with authenticated GitHub CLI, run `python src/cleargrad_course_api/sync_health.py`.
If GitHub suspends all schedules, re-enable both sync and health in Actions.

## Static API

The Pages site exposes:

```text
/version.json
/{semester}/version.json
/{semester}/{snapshot}/all.json
/{semester}/{snapshot}/all.raw.json
/{semester}/{snapshot}/info.json
/{semester}/{snapshot}/manifest.json
/{semester}/{snapshot}/validation.json
/{semester}/{snapshot}/diff.json
/lkg/{semester}/all.json
/lkg/{semester}/manifest.json
/health.json
/cadence.json
/academic-calendar/version.json
/academic-calendar/{academicYear}/{version}/calendar.json
/schemas/*.json
```

`all.json` remains a bare array with the same fields ClearGrad currently
expects, with provably redundant rows canonicalized. `all.raw.json` preserves
the complete upstream array byte-for-byte at the JSON-value level for audit and
reprocessing. Exact copies collapse automatically; description-only variants
keep the most informative description; every other conflict remains visible
and is reported instead of guessed. Provenance, both checksums, schema versions,
and validation results live in adjacent files.

## NSYSU academic calendar

The [OAA calendar index](https://oaa.nsysu.edu.tw/p/403-1003-1896-1.php?Lang=zh-tw)
is checked daily at 04:17 Asia/Taipei (20:17 UTC) by `academic-calendar.yml`.
The job can also be run manually on the default branch. It checks Chinese
iCalendar attachments, not the course selection schedule or the latest
semester in the course API. No new service or secret is required.

Read `years["115"].gradeDeadlines["1151"]` in the calendar index for the
inclusive teacher grade submission date (Taipei). `latest` is the greatest
published academic year, not necessarily the current one. Each year has a
monotonically increasing integer `version`, an official article `sourceUrl`
and an append-only `history` (UTC timestamp, version and SHA-256 of canonical
JSON). For example, revision 1 of year 115 is at
`/academic-calendar/115/1/calendar.json`. Events use local ISO dates and
exclusive ends. Temporary attachment URLs, file metadata, alarms and event
UIDs are not published and do not cause revisions.

Only validated changes are committed under `data/academic-calendar/`.
The next **regular** Pages build stages the verified archive alongside the
courses, even on a deferred crawl. This avoids additional course requests;
allow for the normal cadence and scheduler delays. This archive does not
use the five-snapshot course retention limit. Missing years are preserved.

After installing the project, run these from the repository root:

```sh
python -m cleargrad_course_api.academic_calendar audit
python -m cleargrad_course_api.academic_calendar refresh
python -m cleargrad_course_api.academic_calendar stage --output site
```

Only `refresh` contacts OAA. An incomplete feed, conflicting/missing deadlines,
missing term boundaries, or a drop of over 20% in the number of events blocks
the refresh. Inspect the source and rerun after recovery. For a legitimate
format change, update the parser and fixtures before retrying; do not edit
old revisions. A checksum mismatch blocks staging; restore verified files
from Git before publishing.

## Publication safety gates

A fetched snapshot is rejected when any of the following is true:

- the payload is not a JSON array;
- fewer than 500 course sections are present;
- required compatibility fields are missing;
- a course id/name is empty or `classTime` is not a seven-day array;
- numeric enrollment/capacity fields are invalid;
- more than 5% of section identities are duplicated;
- the row count falls more than 10% from the previous accepted snapshot;
- stable section identities or populated class-time coverage collapse;
- a fallback candidate loses a significant share of one opening department,
  even when unrelated rows keep the total course count unchanged;
- fallback `restrict`, `select`, `selected`, or `remaining` coverage collapses
  globally or within an opening department;
- a first mirror snapshot lacks matching completeness records or contains
  course outlines from a different semester;
- the same source version unexpectedly changes checksum.

Rejected data never replaces `/version.json` or `/lkg/...`. The existing Pages
deployment remains the last-known-good snapshot.

For a new current semester only, the configured OpenDev endpoints can supply a
provisional snapshot. Both version indexes, the row and page counts in `info.json`
and `integrity.json`, course outline terms, and the usual catalog validations
must agree. Missing pages, parse failures and schema drift block publication.
The manifest carries `provisional: true` until a complete direct crawl succeeds.
Subsequent provisional updates must pass strict continuity checks against the
previous provisional catalog. Once available, the retained direct snapshot at
`/official-baseline/{semester}/` is the baseline for all fallback comparisons.
A complete direct-official snapshot may
legitimately add, modify, or remove courses; accepted removals remain visible in
the versioned `diff.json`, `diff.txt`, and manifest warnings.

## Update policy

The lightweight workflow gate is scheduled at minutes 7, 22, 37 and 52 each hour.
It reads only the published `cadence.json`. When a full crawl is not due, the
job skips dependency installation, all university requests, snapshot building,
and Pages deployment. Full official crawls use three persistent modes:

- `quiet`: every 12 hours outside active preparation and selection periods;
- `warm`: every 2 hours for 35 days after a newly discovered semester appears;
- `high`: a 15-minute interval for 21 days after the first positive `select`
  or `selected` count. Once a window ends, a new change to nonzero course
  counts or renewed activity after zero starts another 21-day window. Changes
  inside a window do not extend it. The selection comparison ignores capacity,
  free seats, row order, duplicate sections and courses with no selections.

Each interval starts when a sync finishes. GitHub can delay either schedule,
and a full crawl takes additional time. A gate starting at least 15 minutes
late logs the delay, with a warning annotation only in high mode.
Both schedules depend on GitHub Actions. An independent
scheduler can dispatch `sync.yml` with `force=false` to reuse the due-time
check. No external scheduler is required.

The state survives Actions runs in `/cadence.json`. A newly discovered semester
resets the cycle. Repairing an older term preserves the current term's clock.
If only NSYSUCourseAPI fallback data is available, the next official attempt
is due within one hour even in quiet mode. If every upstream
fails, last-known-good course data stays active and the published cadence state
backs off to one hour outside high mode; high mode retains its 15-minute retry.
Manual sync dispatch bypasses the gate by default. Use `mirror_only` to request
a validated mirror sync for one run. The next scheduled crawl uses the official
source again. A deferred sync reports failure after deploying the retry schedule.

The official collector uses at most two concurrent requests, up to five
connection attempts, and a 30-minute total budget. It reports progress every
ten pages and abandons a stalled batch after 180 seconds without a completed
page at the default request timeout. If it fails, the job
tries the NSYSUCourseAPI Pages endpoint and then its raw `gh-pages`
representation. Older fallback data is never allowed to replace a newer
last-known-good snapshot.

The root upstream index is also used for automatic semester discovery. On the
first successful run, every missing semester is backfilled once with its latest
validated snapshot. Later runs update the newest semester and backfill only a
newly discovered semester, so historical catalogs do not generate repeated
network traffic. Third-semester summer catalogs use a 10-row safety floor;
regular catalogs use 500 rows.

## Retention

- every discovered semester keeps at least its final/latest validated snapshot
  indefinitely;
- the active semester keeps the newest five content-changing snapshots;
- both canonical `all.json` and complete `all.raw.json` are retained for those
  snapshots;
- retention is version-count based, not day based;
- a semester is not removed merely because it disappears from the latest
  upstream index—the hydrated published root remains authoritative for archive
  discovery.

Five hot snapshots bound Pages size and hydration traffic while the permanent
per-semester snapshot keeps old planning data available. Supabase remains a
separate cold backup and is not involved in adaptive cadence checks or crawls.

Supabase is deliberately excluded from this adaptive workflow. It is a cold
backup, not another live mirror. See
[ClearGrad integration](docs/cleargrad-integration.md) for the read/write
policy.

## Local verification

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
.venv\Scripts\cleargrad-course-api sync --output site
.venv\Scripts\cleargrad-course-api audit --output site
```

The sync command performs network requests. Tests use local fixtures and do not
contact NSYSU, GitHub Pages, or Supabase.

## GitHub Pages setup

1. Create a public repository named `cleargrad-course-api`.
2. Push this project to `main`.
3. Open **Settings → Pages** and select **GitHub Actions** if Pages was not
   automatically enabled by the first workflow run.
4. Run **Sync and deploy course API** once with `workflow_dispatch`.
5. Confirm `/health.json`, then point ClearGrad's primary course source to the
   Pages URL.

No Vercel Serverless Function is used.

## Data status

This API is a planning aid and not an official NSYSU service. Users must verify
enrollment-critical information against the university system.
