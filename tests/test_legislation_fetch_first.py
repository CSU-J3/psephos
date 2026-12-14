"""Legislation reads every Congress.gov page a bill needs before it writes anything.

WHY THIS EXISTS (Corey, 2026-12-11). collect_bill used to upsert the bill row and then fetch
the actions, amendments and related bills page by page, writing as it went, so Turso held an
interactive transaction open across every Congress.gov wait. From the 12-05 12:17Z slot
legislation reached no bill on six straight runs: of 48 bill failures, 35 were Turso dropping a
transaction held open across a Congress.gov wait ("stream not found", or "interactive
transaction was rolled back because the stream was idle for too long"), and 13 were Congress.gov
itself ("GET failed after 4 attempts"), which this does not touch. The first tests drive the
real collect_bill with the HTTP layer and its write batch recorded, and pin the order:
every read, then every write, and no write at all for a bill whose reads fail. The last drives
the real main() over eight bills against a local SQLite file, as tests/test_unit99_legislation
does, and pins the rest of the unit (Corey, 2026-12-11): one bill's failed GET leaves the other
seven written, its ERROR line names the exception's type and its cause's, and the run prints
its timing line. No network.

Run:  pytest tests/test_legislation_fetch_first.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)

import common  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
from collectors import legislation as leg  # noqa: E402

# Captured before any test patches them.
_REAL_CONNECT = db.connect
_REAL_INIT = db.init_db

BASE = "https://api.congress.gov/v3"
ENTRY = {"bill_id": "hr22-119", "congress": 119, "type": "hr", "number": 22}


class _Recorder:
    """Records every HTTP read and every write, in order. `fail_on` names the URL suffix
    whose read raises, standing in for a Congress.gov reply that never came."""

    def __init__(self, fail_on: str | None = None):
        self.events: list[tuple[str, str]] = []
        self.fail_on = fail_on

    def http_get(self, url, params=None, headers=None, timeout=None, throttle=0.0, on_attempt=None):
        suffix = url.split("/hr/22", 1)[1]
        self.events.append(("read", suffix or "detail"))
        if self.fail_on is not None and suffix == self.fail_on:
            raise common.HttpError(504, url, "Gateway Timeout")
        if suffix == "":
            return {"bill": {"title": "Fixture", "sponsors": [{"fullName": "Rep. Fixture"}],
                             "introducedDate": "2025-01-03",
                             "latestAction": {"text": "Referred.", "actionDate": "2025-01-03"},
                             "cosponsors": {"count": 3}}}
        if suffix == "/actions":
            return {"actions": [{"actionDate": "2025-01-03", "text": "Introduced."},
                                {"actionDate": "2025-04-10", "text": "Passed the House."}],
                    "pagination": {"count": 2}}
        if suffix == "/amendments":
            return {"amendments": [{"congress": 119, "type": "HAMDT", "number": 5}],
                    "pagination": {"count": 1}}
        if suffix == "/relatedbills":
            return {"relatedBills": [{"congress": 119, "type": "S", "number": 128,
                                      "relationshipDetails": [{"type": "Identical bill"}]}],
                    "pagination": {"count": 1}}
        raise AssertionError(f"unexpected URL {url}")

    def batch(self, conn, statements):
        """db.batch: each statement's table, in the batch's order, and one row each."""
        for sql, _ in statements:
            self.events.append(("write", sql.split(" INTO ", 1)[1].split()[0]))
        return [1] * len(statements)


@pytest.fixture
def recorder(monkeypatch):
    def make(fail_on=None):
        r = _Recorder(fail_on)
        monkeypatch.setattr(common, "http_get", r.http_get)
        monkeypatch.setattr(db, "batch", r.batch)
        return r
    return make


def _collect():
    return leg.collect_bill(object(), BASE, "fixture-key", 0.0, ENTRY, "A", "1",
                            set(), {"hr22-119"})


def test_every_read_comes_before_the_first_write(recorder):
    r = recorder()
    counts = _collect()
    kinds = [k for k, _ in r.events]
    first_write = kinds.index("write")
    assert "read" not in kinds[first_write:], r.events
    assert [x for k, x in r.events if k == "read"] == ["detail", "/actions", "/amendments",
                                                       "/relatedbills"]
    # The writes are the old ones, in the old order: the bill row, then per action its
    # bill_actions and items rows, then the two relations.
    assert [x for k, x in r.events if k == "write"] == [
        "bills", "bill_actions", "items", "bill_actions", "items",
        "bill_relations", "bill_relations"]
    assert {k: counts[k] for k in ("bill_id", "new_actions", "new_relations", "new_items")} == {
        "bill_id": "hr22-119", "new_actions": 2, "new_relations": 2, "new_items": 2}
    # The timing the run's lines are made of: four reads, and the write opened after the last.
    t = counts["timing"]
    assert [label for _, label in t["reads"]] == ["detail", "actions", "amendments",
                                                  "relatedbills"]
    assert t["write_opened_at"] >= t["last_read_at"]


@pytest.mark.parametrize("fail_on", ["", "/actions", "/amendments", "/relatedbills"])
def test_a_bill_whose_reads_fail_writes_nothing(recorder, fail_on):
    """The old shape wrote the bill row, and every action before a failed amendments page,
    into a transaction the handler then discarded. Now the failure lands before any write."""
    r = recorder(fail_on=fail_on)
    with pytest.raises(common.HttpError):
        _collect()
    assert not any(k == "write" for k, _ in r.events), r.events


# --- main() over eight bills, one of whose reads fails ---------------------------------

FAKE_KEY = "FIXTUREKEY-fetchfirst-0123456789"
KEY_ENV = "PSEPHOS_FIXTURE_CONGRESS_KEY_FF"
EIGHT = [{"bill_id": f"hr{n}-119", "congress": 119, "type": "hr", "number": n}
         for n in (22, 7296, 7300, 9368, 1, 2, 3, 4)]
FAILS = "hr9368-119"


def _eight_bills_upstream(url, params=None, headers=None, timeout=None, throttle=0.0,
                          on_attempt=None):
    assert params and params.get("api_key") == FAKE_KEY
    stem = url.split("/bill/119/hr/", 1)[1]
    number, _, suffix = stem.partition("/")
    if f"hr{number}-119" == FAILS and suffix == "amendments":
        exc = common.RetriesExhausted(f"GET failed after 4 attempts: {url}", None, "")
        # The transport cause's text carries the query string, the key's place.
        exc.__cause__ = ReadTimeoutStandIn(f"Read timed out: {url}?api_key={FAKE_KEY}")
        raise exc
    if suffix == "":
        return {"bill": {"title": f"Fixture {number}", "sponsors": [{"fullName": "Rep. F"}],
                         "introducedDate": "2025-01-03",
                         "latestAction": {"text": "Referred.", "actionDate": "2025-01-03"},
                         "cosponsors": {"count": 1}}}
    if suffix == "actions":
        return {"actions": [{"actionDate": "2025-01-03", "text": f"Introduced {number}."}],
                "pagination": {"count": 1}}
    field = {"amendments": "amendments", "relatedbills": "relatedBills"}[suffix]
    return {field: [], "pagination": {"count": 0}}


class ReadTimeoutStandIn(TimeoutError):
    """Stands in for requests' ReadTimeout; only its type name reaches the ERROR line."""


def test_one_bills_failed_get_leaves_the_other_seven_written(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "ff.db")
    _REAL_INIT(path)
    monkeypatch.setattr(config, "load_env", lambda *a, **k: None)   # never read .env
    monkeypatch.setattr(db, "init_db", lambda *a, **k: _REAL_INIT(path))
    monkeypatch.setattr(db, "connect", lambda *a, **k: _REAL_CONNECT(path))
    monkeypatch.setattr(config, "load_sources", lambda *a, **k: {"legislation": {
        "api": {"base": BASE, "key_env": KEY_ENV},
        "default_grade": {"source": "A", "info": "1"},
        "watchlist": [dict(b) for b in EIGHT],
    }})
    monkeypatch.setattr(common, "http_get", _eight_bills_upstream)
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)

    assert leg.main() == 0

    out, err = capsys.readouterr()
    conn = _REAL_CONNECT(path)
    try:
        written = sorted(r[0] for r in conn.execute("SELECT bill_id FROM bills").fetchall())
        actions = conn.execute("SELECT COUNT(*) FROM bill_actions").fetchone()[0]
    finally:
        conn.close()
    assert written == sorted(b["bill_id"] for b in EIGHT if b["bill_id"] != FAILS)
    assert actions == 7
    # The failed bill's ERROR line names the exception's type and its cause's, and never
    # the cause's text, which carried the key.
    line = next(ln for ln in err.splitlines() if FAILS in ln)
    assert "ERROR: RetriesExhausted from ReadTimeoutStandIn: GET failed after 4 attempts" in line
    assert FAKE_KEY not in out and FAKE_KEY not in err
    # Each written bill's line carries its read and write moments, and the run prints one
    # timing line: every write opened after its bill's last read.
    assert sum(1 for ln in out.splitlines() if "write opened" in ln) == 7
    timing = [ln for ln in out.splitlines() if ln.startswith("legislation timing:")]
    assert len(timing) == 1
    assert "writes opened after their bill's last read: 7 of 7" in timing[0]
