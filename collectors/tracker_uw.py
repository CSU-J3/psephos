"""UW SDRI DOJ-suit tracker scraper -> data/doj_cases.json  (handoff 4a).

Pure discovery: fetch the University of Wisconsin State Democracy Research
Initiative tracker of DOJ lawsuits seeking states' voter data, parse its one
server-rendered <table>, and emit a committed, deterministic seed artifact the
litigation collector consumes (4b). No CourtListener calls here, and one database
write: this run's `channel_runs` row, `ok` on a parse and `unparsed` on a miss.

A PAGE THAT YIELDS NO PARSE KEEPS THE PRIOR ARTIFACT (Corey, 2026-12-20). Nothing here
tries to get past the tracker's bot check: no browser, no challenge solving, no proxy and
no User-Agent but psephos's own. A run whose two fetches yield no parse, whatever the
reply, logs what it met, writes no artifact, so litigation reads the one the last parse
committed, and exits 0. The lane goes red at the Verdict on a last good parse 24 hours
old, its newest `ok` row (tools/collect_verdict.py). That reads the parse and never the
page's title, which is the site's prose, so a page that stops parsing for any reason
reads red within a day.

The table reflects CURRENT posture: an appealed case shows the *circuit* docket
in "Current Federal Court" / "Current Case Number", not the district one, so v1
seeds the current docket (what the table gives cleanly). Acceptable for v1 --
appealed cases track the appeal, not the full district history.

Determinism is the point: sorted by (state, docket_number) with sorted object
keys and NO wall-clock, so the artifact is byte-identical on an unchanged
tracker (extends the empty-diff proof; a real diff means the tracker moved).

Run from the repo root:  python -m collectors.tracker_uw
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from bs4 import BeautifulSoup

import common
import config
import db
import run_signals

ARTIFACT_PATH = "data/doj_cases.json"
USER_AGENT = "psephos/0.1 (+https://github.com/CSU-J3/psephos)"
CATEGORY = "voter-data"

# Court name (the tracker's "Current Federal Court" cell text) -> CourtListener
# court id, for the litigation collector's exact docket_number+court resolution.
# EVERY id below was verified against CourtListener /api/rest/v4/courts/{id}/ --
# a wrong id makes resolve_docket return 0 and SILENTLY skip the case. The 32
# districts are exactly the states in the tracker (verify-on-demand: add + verify
# a new district only when a row needs it). The 13 courts of appeals are a closed,
# fully-verified set, pre-populated so any future appeal maps without a code change.
COURT_IDS = {
    # District courts (verified 1:1 against CourtListener /courts/)
    "District of Arizona": "azd",
    "Central District of California": "cacd",
    "District of Colorado": "cod",
    "District of Connecticut": "ctd",
    "District of D.C.": "dcd",
    "District of Delaware": "ded",
    "Middle District of Georgia": "gamd",
    "Northern District of Georgia": "gand",
    "District of Hawaii": "hid",
    "District of Idaho": "idd",
    "Central District of Illinois": "ilcd",
    "Eastern District of Kentucky": "kyed",
    "District of Maine": "med",
    "District of Maryland": "mdd",
    "District of Massachusetts": "mad",
    "Western District of Michigan": "miwd",
    "District of Minnesota": "mnd",
    "District of Nevada": "nvd",
    "District of New Hampshire": "nhd",
    "District of New Jersey": "njd",
    "District of New Mexico": "nmd",
    "Northern District of New York": "nynd",
    "Western District of Oklahoma": "okwd",
    "District of Oregon": "ord",
    "Western District of Pennsylvania": "pawd",
    "District of Rhode Island": "rid",
    "District of Utah": "utd",
    "District of Vermont": "vtd",
    "Eastern District of Virginia": "vaed",
    "Western District of Washington": "wawd",
    "Southern District of West Virginia": "wvsd",
    "Western District of Wisconsin": "wiwd",
    # Courts of appeals (closed set, all 13 verified against CourtListener /courts/)
    "First Circuit": "ca1",
    "Second Circuit": "ca2",
    "Third Circuit": "ca3",
    "Fourth Circuit": "ca4",
    "Fifth Circuit": "ca5",
    "Sixth Circuit": "ca6",
    "Seventh Circuit": "ca7",
    "Eighth Circuit": "ca8",
    "Ninth Circuit": "ca9",
    "Tenth Circuit": "ca10",
    "Eleventh Circuit": "ca11",
    "D.C. Circuit": "cadc",
    "Federal Circuit": "cafc",
}

# The alias set carries its OWN name rather than sitting inline in COURT_IDS above,
# because it is pinned against the read layer: web/lib/court.ts maps the same two
# spellings to the courts' NAMES for display, and tests/test_court_alias_agreement.py
# fails if either side gains or loses a key. Inline entries could not be imported
# without also importing 45 real court names, so the agreement test would have had to
# parse this file to find them.
#
# ALIASES -- the tracker's spellings, not the courts' names.
#
# The block above is a closed set and was verified as one: all 13 courts of appeals,
# spelled the way CourtListener spells them. What it is closed OVER is the vocabulary
# of court names. The UW artifact is written in a different vocabulary -- whatever the
# tracker's authors typed -- and on two rows the two disagree. 'Eighth District' is not
# a court at all; the Eighth Circuit is. 'DC Circuit' is the right court missing its
# periods. Neither was a key here, so `COURT_IDS.get(court)` returned None, court_id
# was null, and `collect_case` took its B2-only branch on both rows forever: no
# request was ever made for them, so they read as unresolved rather than as failed.
# That is what coverage_audit's section 1 was reporting for seventeen days.
#
# Aliases are the bridge, and they belong HERE rather than in a normalizer upstream,
# because the stored `court` string is a join key -- the reuse lookup in collect_case,
# coverage_audit's (docket_number, court) seed join, and the byte-identical overwrite
# between a tracker row and a config seed all match on it verbatim. Rewriting the
# value would break those three; mapping it to the right court_id breaks nothing.
#
# This is a bridge, not a fix for the class. An alias only exists once someone has
# noticed the miss. The guard is Unit C's vocabulary alarm: every distinct court
# string in the artifact must classify, and an unclassified one fails loudly instead
# of falling through to a null court_id and silence. Until that ships, the WARN this
# module already prints on an unmapped court is the only signal, and it goes to a
# stderr nothing reads -- which is the whole reason these two rows survived.
COURT_ALIASES = {
    "Eighth District": "ca8",       # UW's spelling for the Eighth Circuit (MN, 26-2679)
    "DC Circuit": "cadc",           # UW's spelling for the D.C. Circuit (DC, 26-5296)
}

# Merged in, so every existing reader -- COURT_IDS.get(court) in parse_rows, the
# lowercase-slug test -- sees one map and behaves exactly as before.
COURT_IDS.update(COURT_ALIASES)

REQUIRED_COLUMNS = ("State", "Current Federal Court", "Current Case Number")
ROW_COUNT_MIN, ROW_COUNT_MAX = 25, 40   # ~32 physical rows (31 jurisdictions, GA doubled)

# A page that parses to no suit table is fetched once more, this long after the first
# (Corey, 2026-12-11). Seven misses from 11-28 to 12-12 each raised 0.57 to 0.83s after
# legislation's last line, against 1.38 to 2.30s to "wrote 32 cases" on runs that read the
# page: a fast success-status reply without the table, and a later run cleared each one.
# Since 2026-12-20 every miss is fetched once more, a fetch that raises among them.
FETCH_ATTEMPTS = 2
RETRY_DELAY_S = 60.0


def _clean(text: str | None) -> str:
    """Collapse whitespace and drop NBSP; an empty/NBSP-only cell becomes ''."""
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def _state_name(state: str) -> str:
    """Provisional-caption state: drop a trailing footnote marker like ' (1)'."""
    return re.sub(r"\s*\(\d+\)\s*$", "", state).strip()


def _notes(claims: str, status: str, key_decisions: str) -> str:
    """The B2 framing: what the case is about, from tracker prose (never the docket)."""
    parts = []
    if claims:
        parts.append(f"Claims: {claims}")
    if status:
        parts.append(f"Status: {status}")
    if key_decisions:
        parts.append(f"Key decisions: {key_decisions}")
    return " | ".join(parts)


def _find_suit_table(soup: BeautifulSoup):
    """The one table whose header carries 'Current Case Number'."""
    for table in soup.find_all("table"):
        head = table.find("thead") or table
        if "Current Case Number" in head.get_text(" ", strip=True):
            return table
    raise RuntimeError("suit table not found (no table header contains 'Current Case Number')")


def parse_table(html: str) -> list[dict]:
    """Parse the tracker HTML into sorted seed dicts. Pure -- no network, no I/O.

    Warns (never raises) on a court name missing from COURT_IDS and on a row
    count far from the ~32 expected; a wrong-shaped layout is surfaced loudly,
    not silently mis-scraped.
    """
    soup = BeautifulSoup(html, "html.parser")
    table = _find_suit_table(soup)

    head = table.find("thead") or table
    headers = [_clean(th.get_text()) for th in head.find_all(["th", "td"])]
    idx = {h: i for i, h in enumerate(headers)}
    missing = [c for c in REQUIRED_COLUMNS if c not in idx]
    if missing:
        raise RuntimeError(f"tracker layout changed: missing columns {missing}; headers={headers}")

    body = table.find("tbody") or table
    rows: list[dict] = []
    for tr in body.find_all("tr"):
        cells = tr.find_all(["td", "th"])
        if len(cells) < len(headers):
            continue  # a colspan footnote row, not a data row

        def col(name: str) -> str:
            return _clean(cells[idx[name]].get_text(" ", strip=True)) if name in idx else ""

        state = col("State")
        if not state:
            continue
        court = col("Current Federal Court")
        court_id = COURT_IDS.get(court)
        if court_id is None:
            print(f"WARN unmapped court {court!r} (state {state!r}) -> court_id null; "
                  f"add + verify its CourtListener id in COURT_IDS", file=sys.stderr)
        rows.append({
            "caption": f"United States v. {_state_name(state)}",
            "category": CATEGORY,
            "court": court,
            "court_id": court_id,
            "docket_number": col("Current Case Number"),
            "notes": _notes(col("Claims"), col("Status"), col("Key Decisions")),
            "state": state,
        })

    _warn_on_shape(rows)
    rows.sort(key=lambda r: (r["state"], r["docket_number"]))
    return rows


def _warn_on_shape(rows: list[dict]) -> None:
    if not (ROW_COUNT_MIN <= len(rows) <= ROW_COUNT_MAX):
        print(f"WARN parsed {len(rows)} rows, expected ~32 -- tracker layout may have changed",
              file=sys.stderr)
    unmapped = [r["state"] for r in rows if r["court_id"] is None]
    if unmapped:
        print(f"WARN {len(unmapped)} row(s) with no court_id (will not resolve): {unmapped}",
              file=sys.stderr)


def serialize(rows: list[dict]) -> str:
    """Deterministic artifact text: sorted keys, indented, LF, no wall-clock."""
    return json.dumps(rows, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def write_artifact(rows: list[dict], path: str = ARTIFACT_PATH) -> str:
    text = serialize(rows)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return text


def tracker_url(sources: dict | None = None) -> str:
    """The UW SDRI tracker url from config (already in litigation.seed_trackers)."""
    src = sources or config.load_sources()
    for t in src["litigation"].get("seed_trackers", []):
        if "statedemocracy.law.wisc.edu" in (t.get("url") or ""):
            return t["url"]
    raise RuntimeError("UW SDRI tracker url not found in litigation.seed_trackers")


def describe_response(resp, attempt: int) -> str:
    """One line naming what a fetch met: its HTTP status, byte count, content type and
    <title>. No log before this named the reply behind a miss. The content type and title
    are the server's text, so each goes through run_signals.quote: every URL's query
    dropped, every credential in the env replaced, every control and format character
    escaped, truncated. A newline in either prints as `\\n` on this one line, so no line
    of the server's can start with `::`, which the runner reads as a workflow command
    (Corey, 2026-12-13)."""
    secrets = run_signals.env_secrets()
    try:
        soup = BeautifulSoup(resp.text, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        shown = run_signals.quote(title, secrets) if title else "(none)"
    except Exception:
        # The parser that rejected the page rejects it here too (ParserRejectedMarkup).
        shown = "(unreadable)"
    ctype = resp.headers.get("content-type") or ""
    return (f"tracker_uw: attempt {attempt} of {FETCH_ATTEMPTS} met HTTP {resp.status_code}, "
            f"{len(resp.content)} bytes, content-type "
            f"{run_signals.quote(ctype, secrets) if ctype else '(none)'}, title {shown}")


def _first_line(exc: BaseException, secrets) -> str:
    """An exception's type and its message's first line, scrubbed and escaped."""
    first = (str(exc).splitlines() or [""])[0]
    return f"{type(exc).__name__}: {run_signals.scrub(first, secrets, escape=True)}"


def _why(exc: BaseException) -> str:
    """A parse failure's text: parse_table's own RuntimeError reads as its message, which
    names what was missing; any other exception carries its type."""
    return str(exc) if type(exc) is RuntimeError else f"{type(exc).__name__}: {exc}"


def fetch_rows(url: str, get=None, sleep=None,
               delay: float = RETRY_DELAY_S) -> tuple[list[dict], str]:
    """Fetch the tracker page and parse it: the rows and '' on a parse, or no rows and the
    last miss's line after two fetches that yielded none (Corey, 2026-12-20). A miss is a
    fetch that raised, an error status or common._get's retries spent among them, a page
    whose parse raised (the suit table missing, its columns, markup the parser rejects), or
    a parse with no rows. Each miss prints one line naming what the fetch met, its status,
    size, content type and title, or the exception a raised fetch carried, and the parse's
    message beside it, scrubbed; the first is fetched again after `delay` seconds. Nothing
    raises from here: a miss reads green, and the Verdict reads the lane's age off its last
    good parse. `get` and `sleep` are the tests' seams."""
    get = get or common.http_get_response
    sleep = sleep or time.sleep
    secrets = run_signals.env_secrets()
    line = ""
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            resp = get(url, headers={"User-Agent": USER_AGENT})
        except Exception as exc:
            # An HttpError's message is one line ending in the reply's body, escaped
            # (Corey, 2026-12-21), so its first line is all of it; another exception's
            # first line ends at its first newline. common._get's RetriesExhausted names no
            # cause after a transport failure and chains it, so the cause goes on the line
            # too: a timeout, a refused connection, a DNS or TLS failure (the review of
            # this unit, 2026-12-21).
            line = (f"tracker_uw: attempt {attempt} of {FETCH_ATTEMPTS} raised "
                    f"{_first_line(exc, secrets)}")
            if exc.__cause__ is not None:
                line += f" ({_first_line(exc.__cause__, secrets)})"
        else:
            try:
                rows = parse_table(resp.text)
            except Exception as exc:
                rows, why = [], _why(exc)
            else:
                why = "parsed 0 rows"
            if rows:
                return rows, ""
            line = (f"{describe_response(resp, attempt)}; "
                    f"{run_signals.scrub(why, secrets, escape=True)}")
        last = attempt == FETCH_ATTEMPTS
        print(line + ("" if last else f"; fetching again in {delay:g}s"), file=sys.stderr)
        if not last:
            sleep(delay)
    return [], line


def prior_artifact(path: str = ARTIFACT_PATH) -> str:
    """What litigation reads after a miss: the artifact the last parse wrote, and its row
    count."""
    try:
        count = len(json.loads(Path(path).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return f"no prior artifact at {path}; litigation runs on the config seeds alone"
    except (OSError, ValueError, TypeError) as exc:
        # TypeError: JSON with no length, `null` or a number, which no write_artifact makes.
        return f"the prior artifact at {path} does not read ({type(exc).__name__})"
    return f"the prior artifact stands, {count} cases in {path}"


def record(sig: run_signals.RunSignals) -> None:
    """Write this run's row, the one database write tracker_uw makes. A database it can't
    open prints a line and leaves the run without a tracker_uw row, which the Verdict reads
    red as unrecorded; the artifact this run wrote or kept stands either way, so the
    collector still exits 0, as RunSignals.flush does on a failed write."""
    try:
        conn = db.connect()
    except Exception as exc:
        print(f"  {sig.channel}: could not open the database to record this run; the verdict "
              f"step will read it as unrecorded -- {run_signals.scrub(str(exc), sig.secrets)}",
              file=sys.stderr)
        return
    try:
        sig.flush(conn)
    finally:
        conn.close()


def main() -> int:
    config.load_env()
    sig = run_signals.RunSignals(run_signals.TRACKER)
    rows, miss = fetch_rows(tracker_url())
    if rows:
        write_artifact(rows, ARTIFACT_PATH)
        mapped = sum(1 for r in rows if r["court_id"])
        print(f"wrote {len(rows)} cases to {ARTIFACT_PATH} ({mapped} resolvable, "
              f"{len(rows) - mapped} unmapped)")
        sig.record(run_signals.OK, f"parsed {len(rows)} cases")
    else:
        print(f"tracker_uw: no parse on {FETCH_ATTEMPTS} fetches; {prior_artifact(ARTIFACT_PATH)}")
        sig.record(run_signals.UNPARSED, miss.removeprefix("tracker_uw: "))
    record(sig)
    return 0


if __name__ == "__main__":
    raise SystemExit(run_signals.guarded("tracker_uw", main))
