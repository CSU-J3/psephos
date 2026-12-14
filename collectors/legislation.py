"""Legislation collector — Congress.gov API.

For each watchlist bill (config/sources.yaml -> legislation.watchlist) this pulls
the bill, its actions, amendments, and related bills, then:
  - upserts the bill into `bills`,
  - appends new rows to `bill_actions` and `bill_relations`,
  - writes an `items` row (grade A1) for each newly seen action.

The amendments and related-bills endpoints are the point: they catch a SAVE-Act
provision being attached to an unrelated vehicle (S. 1383).

Run from the repo root:  python -m collectors.legislation
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone

import common
import config
import db
import run_signals

SOURCE_ID = "congress-gov"
CHANNEL = "legislation"
PAGE_LIMIT = 250  # Congress.gov max page size

# bill_type -> congress.gov web-URL chamber segment
_WEB_CHAMBER = {
    "hr": "house-bill",
    "s": "senate-bill",
    "hjres": "house-joint-resolution",
    "sjres": "senate-joint-resolution",
    "hconres": "house-concurrent-resolution",
    "sconres": "senate-concurrent-resolution",
    "hres": "house-resolution",
    "sres": "senate-resolution",
}


def bill_web_url(congress: int, bill_type: str, number: int) -> str:
    chamber = _WEB_CHAMBER.get(bill_type, "bill")
    return f"https://www.congress.gov/bill/{congress}th-congress/{chamber}/{number}"


def related_id(congress, bill_type, number) -> str:
    """Build a psephos bill_id (e.g. 's1383-119') from API type/number/congress."""
    return f"{str(bill_type).lower()}{number}-{congress}"


def map_relation(rel_text: str | None, related_bill_id: str, current_is_vehicle: bool,
                 vehicle_ids: set[str], watch_ids: set[str]) -> str:
    """Classify a related-bill link, flagging the vehicle maneuver.

    'vehicle' fires only when the link crosses between the vehicle bill and a
    *watched* substantive bill (in either direction) -- that cross-link is the
    maneuver. A vehicle bill's other related bills are classified normally.
    """
    crosses = (
        (current_is_vehicle and related_bill_id in watch_ids and related_bill_id not in vehicle_ids)
        or (not current_is_vehicle and related_bill_id in vehicle_ids)
    )
    if crosses:
        return "vehicle"
    t = (rel_text or "").lower()
    if "identical" in t:
        return "identical"
    if "companion" in t:
        return "companion"
    if "procedural" in t:
        return "procedural"
    return "related"


def _stamp(t: float) -> str:
    """A wall-clock instant as HH:MM:SS.mmmZ, for the timing lines."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S.%f")[:-3] + "Z"


def _get(url: str, params: dict, throttle: float, reads: list | None, label: str) -> dict:
    """common.http_get, appending (seconds, label) to `reads` when it is given. The seconds
    leave out the throttle's spacing, which common._get sleeps before each request, so the
    figure is Congress.gov's own time."""
    start = time.monotonic()
    data = common.http_get(url, params=params, throttle=throttle)
    if reads is not None:
        reads.append((max(0.0, time.monotonic() - start - throttle), label))
    return data


def fetch_page_list(base: str, path: str, key: str, field: str, throttle: float,
                    reads: list | None = None) -> list:
    """Fetch every page of a list endpoint, accumulating `field` items."""
    out: list = []
    offset = 0
    label = path.rsplit("/", 1)[-1]
    while True:
        data = _get(
            f"{base}{path}",
            {"api_key": key, "format": "json", "limit": PAGE_LIMIT, "offset": offset},
            throttle, reads, label,
        )
        batch = data.get(field) or []
        out.extend(batch)
        count = data.get("pagination", {}).get("count")
        offset += PAGE_LIMIT
        if not batch or len(batch) < PAGE_LIMIT:
            break
        if count is not None and offset >= count:
            break
    return out


def register_source(conn, base: str, gsource: str, ginfo: str) -> None:
    db.upsert(conn, "sources", {
        "id": SOURCE_ID,
        "name": "Congress.gov API",
        "channel": CHANNEL,
        "kind": "api",
        "url": base,
        "admiralty_source": gsource,
        "admiralty_info": ginfo,
        "enabled": 1,
        "notes": "Primary government record; federal bills, actions, amendments, related bills.",
    }, pk="id")


def fetch_bill(base: str, key: str, throttle: float, entry: dict) -> dict:
    """Every Congress.gov read one watchlist bill needs, made before anything is written.

    FETCH FIRST, THEN WRITE (Corey, 2026-12-11). The writes used to interleave with these
    reads: the bill row was upserted, then the actions, amendments and related bills were
    fetched page by page, each followed by its inserts. So Turso held an interactive
    transaction open across every Congress.gov wait. From the 12-05 12:17Z slot legislation
    reached no bill on six straight runs and its receipt went stale. Of their 48 bill
    failures, 29 were Turso's "stream not found" and 6 its idle rollback ("interactive
    transaction was rolled back because the stream was idle for too long", SQLITE_BUSY), each
    on a transaction held open across a Congress.gov wait; 13 were Congress.gov's own "GET
    failed after 4 attempts", which this does not touch. Now no transaction is open while a
    request waits, and a bill whose reads fail writes nothing."""
    stem = f"/bill/{entry['congress']}/{entry['type']}/{entry['number']}"
    reads: list = []
    detail = _get(f"{base}{stem}", {"api_key": key, "format": "json"}, throttle, reads,
                  "detail").get("bill", {})
    return {
        "detail": detail,
        "actions": fetch_page_list(base, f"{stem}/actions", key, "actions", throttle, reads),
        "amendments": fetch_page_list(base, f"{stem}/amendments", key, "amendments", throttle,
                                      reads),
        "related": fetch_page_list(base, f"{stem}/relatedbills", key, "relatedBills", throttle,
                                   reads),
        # Read after the last request returned: the moment the bill's write may open.
        "reads": reads,
        "last_read_at": time.time(),
    }


def collect_bill(conn, base: str, key: str, throttle: float, entry: dict,
                 gsource: str, ginfo: str, vehicle_ids: set[str], watch_ids: set[str]) -> dict:
    """Collect one watchlist bill: every read first (fetch_bill), then every write as one
    batch. Returns a per-bill counts summary."""
    fetched = fetch_bill(base, key, throttle, entry)
    return write_bill(conn, entry, fetched, gsource, ginfo, vehicle_ids, watch_ids)


def write_bill(conn, entry: dict, fetched: dict, gsource: str, ginfo: str,
               vehicle_ids: set[str], watch_ids: set[str]) -> dict:
    """Write one bill's fetched record as ONE batch (Corey, 2026-12-13): every statement
    built first, then sent to Turso in one pipeline request, one round trip, that commits
    whole or not at all (db.batch). S. 1383's write is 438 statements, and one round trip
    each made it 1.70s from a us-west-2 runner and 68.62s from eastus2 (run 48987971127).
    A batch cannot branch between statements, so each action's items row is inserted on the
    condition that its bill_actions row just was (`after_change`), as the `if` did before.
    Every statement is an upsert or an INSERT OR IGNORE, so the batch's one retry on a
    transport error is safe. `timing` carries the moment the write opened, the moment the
    last read returned, and the reads, for the caller's timing lines."""
    timing = {"reads": fetched.get("reads", []), "last_read_at": fetched.get("last_read_at"),
              "write_opened_at": time.time()}
    bill_id = entry["bill_id"]
    congress = entry["congress"]
    bill_type = entry["type"]
    number = entry["number"]
    is_vehicle = bool(entry.get("is_vehicle"))
    detail = fetched["detail"]

    sponsors = detail.get("sponsors") or []
    sponsor = sponsors[0].get("fullName") if sponsors else None
    latest = detail.get("latestAction") or {}
    cosponsors = detail.get("cosponsors") or {}
    web_url = bill_web_url(congress, bill_type, number)

    statements = [db.upsert_sql("bills", {
        "bill_id": bill_id,
        "congress": congress,
        "bill_type": bill_type,
        "number": number,
        "title": detail.get("title"),
        "short_title": entry.get("short_title"),
        "sponsor": sponsor,
        "introduced_at": common.to_iso(detail.get("introducedDate")),
        "latest_action": latest.get("text"),
        "latest_action_at": common.to_iso(latest.get("actionDate")),
        "status": latest.get("text"),
        "is_vehicle": 1 if is_vehicle else 0,
        "watch_reason": entry.get("watch_reason"),
        "cosponsor_count": cosponsors.get("count"),
        "updated_at": common.now_iso(),
    }, pk="bill_id")]
    kinds = ["bill"]

    # Actions -> bill_actions + an items row per newly seen action.
    for action in fetched["actions"]:
        action_at = common.to_iso(action.get("actionDate"))
        action_text = action.get("text")
        if not action_text:
            continue
        statements.append(db.insert_ignore_sql("bill_actions", {
            "bill_id": bill_id,
            "action_at": action_at,
            "action_text": action_text,
            "action_code": action.get("actionCode"),
        }))
        kinds.append("action")
        # Inserted only when the bill_actions row above was new: an items row per newly
        # seen action, as before.
        statements.append(db.insert_ignore_sql("items", {
            "channel": CHANNEL,
            "source_id": SOURCE_ID,
            "source_url": web_url,
            "title": f"{bill_id}: {action_text}"[:300],
            "summary": action_text,
            "occurred_at": action_at,
            "fetched_at": common.now_iso(),
            "admiralty_source": gsource,
            "admiralty_info": ginfo,
            "confidence": None,
            "bill_id": bill_id,
            "case_id": None,
            "content_hash": common.content_hash(bill_id, action_at, action_text),
            "raw_json": json.dumps(action, separators=(",", ":")),
        }, after_change=True))
        kinds.append("item")

    # Amendments to this bill -> bill_relations (relation_type 'amendment').
    for amd in fetched["amendments"]:
        rid = related_id(amd.get("congress", congress), amd.get("type"), amd.get("number"))
        statements.append(db.insert_ignore_sql("bill_relations", {
            "bill_id": bill_id,
            "related_bill_id": rid,
            "relation_type": "amendment",
        }))
        kinds.append("relation")

    # Related bills -> bill_relations (vehicle / identical / companion / ...).
    for rel in fetched["related"]:
        rid = related_id(rel.get("congress"), rel.get("type"), rel.get("number"))
        details = rel.get("relationshipDetails") or [{}]
        rel_text = details[0].get("type") if details else None
        statements.append(db.insert_ignore_sql("bill_relations", {
            "bill_id": bill_id,
            "related_bill_id": rid,
            "relation_type": map_relation(rel_text, rid, is_vehicle, vehicle_ids, watch_ids),
        }))
        kinds.append("relation")

    changed = db.batch(conn, statements)

    def added(kind: str) -> int:
        return sum(1 for k, n in zip(kinds, changed) if k == kind and n > 0)

    return {"bill_id": bill_id, "new_actions": added("action"),
            "new_relations": added("relation"), "new_items": added("item"), "timing": timing}


# api.data.gov's key codes (its developer manual, *General Web Service Error Codes*, read
# 2026-09-28): every one is HTTP 403 and says the key itself cannot be used. R2 (Corey,
# 2026-09-28): each trips the credential line, matched on the parsed `error.code` and never
# the message -- the observed API_KEY_DISABLED message differs from the manual's wording.
KEY_CODES = frozenset({"API_KEY_MISSING", "API_KEY_INVALID", "API_KEY_DISABLED",
                       "API_KEY_UNAUTHORIZED", "API_KEY_UNVERIFIED"})
# A throttle, not a credential failure (R2): a cut-short (R6).
RATE_CODE = "OVER_RATE_LIMIT"


def error_code(body: str) -> str | None:
    """api.data.gov's `error.code`, or None when the body is not its JSON error shape."""
    try:
        data = json.loads(body or "")
    except ValueError:
        return None
    err = data.get("error") if isinstance(data, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    return code if isinstance(code, str) else None


def classify(exc: BaseException, key: str) -> tuple[str, str] | None:
    """(class, evidence) for a failure unit 99 makes loud, else None (a per-bill skip).

    R2: a key code, or ANY 401/403 whose body is not recognised (quoted), is a credential
    failure. OVER_RATE_LIMIT -- on a 429 however it surfaces -- and a spent cap are
    cut-shorts. The evidence never carries the key: quote() scrubs it."""
    if isinstance(exc, common.RateBudgetExhausted):
        code = error_code(exc.body)
        return run_signals.CUT, f"{code or 'rate cap'} ({exc}); remaining bills skipped"
    status = getattr(exc, "status", None) if isinstance(exc, common.RetriesExhausted) \
        else getattr(exc, "status_code", None)
    body = getattr(exc, "body", "") or ""
    # Code first, whatever the status: the manual lists every key code as a 403, but the
    # code is what says the key cannot be used, so a key code on a 400 or a retried 5xx
    # body is a credential failure too.
    code = error_code(body)
    if code in KEY_CODES:
        return run_signals.CREDENTIAL, f"{code} (HTTP {status})"
    if isinstance(exc, common.HttpError) and exc.status_code in (401, 403):
        return run_signals.CREDENTIAL, (f"HTTP {exc.status_code} "
                                        f"{run_signals.quote(exc.body, (key,))}")
    if status == 429 or code == RATE_CODE:
        return run_signals.CUT, f"{error_code(body) or 'HTTP 429'}; remaining bills skipped"
    return None


def timing_line(timings: list[tuple[str, dict]]) -> str | None:
    """The run's one timing line (Corey, 2026-12-11): its slowest read, its longest write
    transaction with the moment that opened, and how many bills' writes opened after their
    last read returned. A scheduled run's log showing every write opened after its reads,
    with no idle rollback or "stream not found" on legislation, is the fetch-first proof."""
    if not timings:
        return None
    reads = [(sec, bill, label) for bill, t in timings for sec, label in t["reads"]]
    after = sum(1 for _, t in timings
                if t["last_read_at"] is not None and t["write_opened_at"] >= t["last_read_at"])
    bill, t = max(timings, key=lambda bt: bt[1]["open_s"])
    if reads:
        sec, read_bill, label = max(reads)
        slow = f"slowest read {sec:.2f}s ({read_bill} {label})"
    else:
        slow = "no reads timed"
    return (f"legislation timing: {slow}; writes opened after their bill's last read: "
            f"{after} of {len(timings)}; longest write open {t['open_s']:.2f}s ({bill}, "
            f"opened {_stamp(t['write_opened_at'])})")


def error_kind(exc: BaseException) -> str:
    """The exception's type, and its cause's type where it was chained from one (a
    RetriesExhausted from a ReadTimeout). Types only: a transport error's text can carry
    the request URL and its query string, the key's place."""
    cause = exc.__cause__ if exc.__cause__ is not None else (
        None if exc.__suppress_context__ else exc.__context__)
    return type(exc).__name__ + (f" from {type(cause).__name__}" if cause is not None else "")


def main() -> int:
    config.load_env()
    db.init_db()
    sources = config.load_sources()
    leg = sources["legislation"]
    base = leg["api"]["base"].rstrip("/")
    key_env = leg["api"]["key_env"]
    key = run_signals.secret(key_env)
    sig = run_signals.RunSignals("legislation", secrets=(key,))
    if not key:
        # R5 (Corey, 2026-09-28): a missing secret skips THIS channel and prints its line;
        # the other channels run, the data commit happens, and the verdict step turns the
        # run red. Formerly config.require_env's SystemExit, which ended the `bash -e` step
        # and cost all six channels plus the export and the commit.
        sig.note(run_signals.MISSING, f"{key_env} is not set")
        conn = db.connect()
        try:
            sig.flush(conn)
        finally:
            conn.close()
        return 0
    rate = leg["api"].get("rate_limit_per_hour")
    throttle = (3600.0 / rate) if rate else 0.0
    gsource, ginfo = config.grade(leg.get("default_grade"))
    watchlist = leg.get("watchlist", [])
    vehicle_ids = {b["bill_id"] for b in watchlist if b.get("is_vehicle")}
    watch_ids = {b["bill_id"] for b in watchlist}

    conn = db.connect()
    timings: list[tuple[str, dict]] = []
    try:
        register_source(conn, base, gsource, ginfo)
        conn.commit()
        for entry in watchlist:
            try:
                counts = collect_bill(conn, base, key, throttle, entry, gsource, ginfo, vehicle_ids, watch_ids)
                conn.commit()
                committed = time.time()
                sig.reached()
                tail = ""
                t = counts.get("timing")
                if t:
                    t["open_s"] = committed - t["write_opened_at"]
                    timings.append((counts["bill_id"], t))
                    last = _stamp(t["last_read_at"]) if t["last_read_at"] is not None else "-"
                    tail = (f"  last read {last}, write opened {_stamp(t['write_opened_at'])}, "
                            f"open {t['open_s']:.2f}s")
                print(
                    f"  {counts['bill_id']:<12} "
                    f"+{counts['new_actions']} actions  "
                    f"+{counts['new_relations']} relations  "
                    f"+{counts['new_items']} items{tail}"
                )
            except Exception as exc:  # one bad bill shouldn't sink the run
                db.recover(conn)      # not rollback(): a dead Hrana stream makes rollback raise
                print(f"  {entry['bill_id']:<12} ERROR: {error_kind(exc)}: {run_signals.safe(exc)}",
                      file=sys.stderr)
                loud = classify(exc, key)
                if loud is not None:
                    sig.note(*loud)
                    if loud[0] == run_signals.CUT:
                        # R6: the rate window is shared across the key, so every later
                        # bill would spend a request on a spent window. Stop here.
                        break
        line = timing_line(timings)
        if line:
            print(line)
        sig.flush(conn)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_signals.guarded("legislation", main))
