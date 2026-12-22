"""Suite for the state getBill queue, oldest deferred first (unit 99's 1a, ruled 2026-12-22).

What is pinned here:
  - an empty queue takes bills exactly as before it existed, bill for bill;
  - the budget is held, at each target's start, for the oldest owed bills of the targets
    still to run, and targets owing bills run first;
  - a bill at the tail of a churning list is fetched on the run after its deferral, where
    the old order deferred it on every run (the starvation probe at f70b655);
  - first in, first out through a storm, a re-deferral keeping its place and first stamp;
  - a failed getBill keeping its place and counting its failure with its scrubbed text;
  - a list read to its end pruning what it no longer owes, and a stopped, refused or
    failed list pruning nothing;
  - a discarded batch's fetched rows sent to the back of the line after the run;
  - an adjourned session owing bills polled every state run until paid (ruled 2026-12-22);
  - a row no polled session can pay stamped once and dropped on the next state run;
  - the Verdict's bound, deferrals > 1 + floor(ahead / budget_min): red on the old order,
    quiet under the queue and through the storms, and a stranded row red once;
  - a standing failure's reds naming each failing row ahead of them with its count and
    last error, ten to a list with the full count (ruled, Corey, 2026-12-22).

Offline: temp SQLite, `common.http_get` faked, `state._now` pinned. main() runs read a
state block this file writes, never config/sources.yaml (the 2026-12-15 invariant).

Run:  pytest tests/test_state_queue.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import common  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import run_signals  # noqa: E402
from collectors import state  # noqa: E402
from tools import collect_verdict as cv  # noqa: E402

BASE = "https://api.legiscan.com/"
KEY = "FIXTUREKEY-0123456789abcdef"
GRADE = ("B", "2")
TERMS = ["voter registration"]
TITLE = "Relating to voter registration"
IDS = {"TX": 143, "GA": 110, "FL": 109, "OH": 135, "PA": 138, "NC": 133}


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


# Tue to Sat: every slot polls active sessions (the previous ET day is Mon to Fri).
POLL_DAYS = [utc(2026, 12, 29, 12, 0), utc(2026, 12, 30, 12, 0), utc(2026, 12, 31, 12, 0),
             utc(2027, 1, 1, 12, 0), utc(2027, 1, 2, 12, 0)]
SUN, MON, TUE = utc(2027, 1, 3, 12, 0), utc(2027, 1, 4, 12, 0), utc(2027, 1, 5, 12, 0)


_REAL_INIT, _REAL_CONNECT = db.init_db, db.connect


def _conn():
    path = os.path.join(tempfile.mkdtemp(), "q.db")
    _REAL_INIT(path)
    conn = _REAL_CONNECT(path)
    state.register_source(conn, BASE, "B", "2")
    conn.commit()
    return conn


def _ml(st, ids, run_no=0, churn=(), titles=None, hashes=None):
    """A master list of `ids` for `st`. A bill in `churn` takes a new hash each run."""
    out = {"session": {"state_id": IDS[st]}}
    for i, bid in enumerate(ids):
        h = (hashes or {}).get(bid) or (f"{bid}-r{run_no}" if bid in churn else f"{bid}-fixed")
        out[str(i)] = {"bill_id": bid, "number": f"{st}{i}", "change_hash": h,
                       "title": (titles or {}).get(bid, TITLE),
                       "url": f"https://legiscan.com/{st}/bill/{st}{i}/2027"}
    return {"status": "OK", "masterlist": out}


def _bill(bid):
    return {"status": "OK", "bill": {"bill_id": bid, "history": [
        {"date": "2026-12-01", "action": f"act {bid}"}]}}


def _session(st, sid, *, sine_die=0, prior=0, h=None):
    return {"session_id": sid, "state_id": IDS[st], "year_start": 2027, "year_end": 2027,
            "prefile": 0, "sine_die": sine_die, "prior": prior, "special": 0,
            "session_name": f"{st} {sid}", "dataset_hash": h or f"h-{st}-{sid}"}


class Legi:
    """A LegiScan: `sessions` {state: [session]}, `lists` {session id or state: payload or
    exception}, `getbill(bid)` a payload, an exception or None for the default."""

    def __init__(self, lists, sessions=None, getbill=None):
        self.lists, self.sessions, self.getbill = lists, sessions or {}, getbill
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=common.DEFAULT_TIMEOUT,
                 throttle=0.0, on_attempt=None):
        if on_attempt is not None:
            on_attempt()
        op = params["op"]
        self.calls.append((op, params.get("state") or params.get("id")))
        if op == "getSessionList":
            st = params.get("state")
            rows = (self.sessions.get(st, []) if st
                    else [r for v in self.sessions.values() for r in v])
            return {"status": "OK", "sessions": rows}
        if op == "getMasterList":
            got = self.lists[params.get("id") or params.get("state")]
            if isinstance(got, Exception):
                raise got
            return got
        if op == "getBill":
            got = self.getbill(params["id"]) if self.getbill else None
            if isinstance(got, Exception):
                raise got
            return got if got is not None else _bill(params["id"])
        raise AssertionError(op)

    def ops(self, op):
        return [a for o, a in self.calls if o == op]


def _targets(conn, pairs, why="active", marker=None):
    """Session targets carrying their queue rows, ordered as plan_targets orders them."""
    owed: dict = {}
    for q in state.read_queue(conn):
        owed.setdefault((q["state"], q["session_id"]), []).append(
            state.Owed(q["seq"], q["bill_id"], q["errors"], q["first_queued_at"]))
    return state.order_targets([state.Target(st, sid, why, marker, tuple(owed.get((st, sid), ())))
                                for st, sid in pairs])


def _collect(monkeypatch, conn, pairs, lists, budget, getbill=None, meter=None):
    fake = Legi(lists, getbill=getbill)
    monkeypatch.setattr(common, "http_get", fake)
    targets = _targets(conn, pairs)
    r = state.collect(conn, BASE, KEY, [st for st, _ in pairs], TERMS, GRADE, budget=budget,
                      throttle=0.0, targets=targets, meter=meter)
    return r, fake.ops("getBill")


def _queue(conn):
    return {r["bill_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM state_deferred ORDER BY seq, bill_id").fetchall()}


def _line(rows):
    """(bill_id, seq, ahead, deferrals) in line order."""
    return [(b, r["seq"], r["ahead"], r["deferrals"]) for b, r in rows.items()]


@pytest.fixture
def clock(monkeypatch):
    now = {"t": POLL_DAYS[0]}
    monkeypatch.setattr(state, "_now", lambda: now["t"])

    def set_(t):
        now["t"] = t
    return set_


class _NoClose:
    def __init__(self, raw):
        self._raw = raw

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._raw, name)


STATE_BLOCK = {"api": {"base": BASE, "key_env": "LEGISCAN_API_KEY"}, "monthly_cap": 10000,
               "cron_ceiling": 8000, "terms": TERMS, "exclude_terms": [],
               "max_getbill_per_run": 500, "default_grade": {"source": "B", "info": "2"}}


@pytest.fixture
def run(monkeypatch, capsys):
    """run(fake, now, budget, states) -> (exit code, stdout, stderr): state.main() on one
    temp DB that persists across the test's calls, its getBill budget pinned, its state
    block this file's."""
    raw = _conn()
    monkeypatch.setattr(config, "load_env", lambda *a, **k: None)
    monkeypatch.setattr(config, "require_env", lambda name: KEY)
    monkeypatch.setattr(db, "init_db", lambda *a, **k: None)
    monkeypatch.setattr(db, "connect", lambda *a, **k: _NoClose(raw))
    monkeypatch.delenv("SLOT", raising=False)

    def go(fake, now, budget, states=("TX", "OH")):
        block = dict(STATE_BLOCK, states=list(states))
        monkeypatch.setattr(config, "load_sources", lambda *a, **k: {"state": block})
        monkeypatch.setattr(state, "_now", lambda: now)
        monkeypatch.setattr(common, "http_get", fake)
        monkeypatch.setattr(state, "run_budget", lambda *a, **k: state.Budget(
            "2026-12", 0, 3, 600, budget, None))
        rc = state.main()
        out = capsys.readouterr()
        return rc, out.out, out.err
    go.conn = raw
    return go


def _deferred_row(conn):
    row = conn.execute("SELECT evidence FROM channel_runs WHERE channel = 'state' "
                       "AND class = 'deferred' ORDER BY written_at DESC").fetchone()
    return row[0] if row else None


# --- the order -----------------------------------------------------------------------


def test_an_empty_queue_takes_bills_exactly_as_today(monkeypatch, clock):
    conn = _conn()
    lists = {1: _ml("TX", [101, 102]), 2: _ml("GA", [201, 202]), 3: _ml("FL", [301])}
    r, order = _collect(monkeypatch, conn, [("TX", 1), ("GA", 2), ("FL", 3)], lists, budget=3)
    assert order == [101, 102, 201]                      # plan order, then list order
    assert _line(_queue(conn)) == [(202, 1, 0, 1), (301, 2, 1, 1)]
    assert state.seen_hash(conn, 202) is None            # a deferral stores no hash
    assert (r["GA/2"]["deferred"], r["FL/3"]["deferred"]) == (1, 1)


def test_main_with_an_empty_queue_makes_todays_calls(run):
    sessions = {"TX": [_session("TX", 9000)], "OH": [_session("OH", 9001)]}
    fake = Legi({9000: _ml("TX", [101, 102]), 9001: _ml("OH", [401])}, sessions)
    rc, out, _ = run(fake, POLL_DAYS[0], budget=500)
    assert rc == 0
    assert fake.calls == [("getSessionList", "TX"), ("getSessionList", "OH"),
                          ("getSessionList", None), ("getMasterList", 9000),
                          ("getBill", 101), ("getBill", 102), ("getMasterList", 9001),
                          ("getBill", 401)]
    assert "getBill queue" not in out and _queue(run.conn) == {}
    assert _deferred_row(run.conn) is None


def test_a_tail_bill_is_fetched_on_the_next_run_despite_head_churn(run):
    """The f70b655 probe through main(): TX's two hashes move every run, OH has one new
    bill, the budget is 2. The old order deferred OH's bill on 5 of 5 runs."""
    sessions = {"TX": [_session("TX", 9000)], "OH": [_session("OH", 9001)]}
    orders = []
    for n, day in enumerate(POLL_DAYS, 1):
        fake = Legi({9000: _ml("TX", [101, 102], n, churn={101, 102}),
                     9001: _ml("OH", [401])}, sessions)
        run(fake, day, budget=2)
        orders.append(fake.ops("getBill"))
        assert cv.state_queue_findings(run.conn, day.isoformat()) == []
    assert orders == [[101, 102], [401, 101], [101, 102], [101, 102], [101, 102]]
    assert state.seen_hash(run.conn, 401) == "401-fixed"
    assert _queue(run.conn) == {}


def test_todays_order_starves_the_tail_and_the_check_reads_red(run, monkeypatch):
    """The replay R9 can't run on history, which holds no deferral in 91 state runs: with
    the hold and the order stood in by today's, the code defers OH's bill every run, and the
    check reads it red from its second deferral. Accepted as R9 (Corey, 2026-12-22)."""
    monkeypatch.setattr(state, "held_head", lambda *a, **k: [])
    monkeypatch.setattr(state, "order_targets", lambda targets: list(targets))
    sessions = {"TX": [_session("TX", 9000)], "OH": [_session("OH", 9001)]}
    for n, day in enumerate(POLL_DAYS, 1):
        fake = Legi({9000: _ml("TX", [101, 102], n, churn={101, 102}),
                     9001: _ml("OH", [401])}, sessions)
        run(fake, day, budget=2)
        assert fake.ops("getBill") == [101, 102]
        got = cv.state_queue_findings(run.conn, day.isoformat())
        if n == 1:
            assert got == []                                 # one deferral: its allowance
        else:
            assert got == [("state", "rotation",
                            "1 queued bill(s) passed over past their rotation, deferrals > 1 + "
                            f"floor(ahead / budget_min): 401 (OH/9001) deferred {n} times "
                            "against 1, 0 ahead at a budget of 2")]
    row = _queue(run.conn)[401]
    assert (row["seq"], row["ahead"], row["deferrals"], row["budget_min"]) == (1, 0, 5, 2)
    assert state.seen_hash(run.conn, 401) is None


def test_a_failing_owed_target_releases_its_slots(monkeypatch, clock):
    """OH holds the two oldest rows and its master list fails every run. It runs first, so
    its failure hands the budget back before any bill is passed over."""
    conn = _conn()
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401, 402])}, budget=0)
    for n in range(1, 4):
        lists = {1: _ml("TX", [101, 102], n, churn={101, 102}), 4: RuntimeError("OH down")}
        _, order = _collect(monkeypatch, conn, [("TX", 1), ("OH", 4)], lists, budget=2)
        assert order == [101, 102]
    assert set(_queue(conn)) == {401, 402}


def test_a_failing_owed_target_run_in_plan_order_starves_the_rest(monkeypatch, clock):
    """The contrast: the hold alone, in plan order, spends TX's budget on OH's rows."""
    conn = _conn()
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401, 402])}, budget=0)
    monkeypatch.setattr(state, "order_targets", lambda targets: list(targets))
    lists = {1: _ml("TX", [101, 102], 1, churn={101, 102}), 4: RuntimeError("OH down")}
    r, order = _collect(monkeypatch, conn, [("TX", 1), ("OH", 4)], lists, budget=2)
    assert order == [] and r["TX/1"]["deferred"] == 2


def test_the_oldest_deferred_take_the_budget_across_targets(monkeypatch, clock):
    conn = _conn()
    stamp = POLL_DAYS[0].isoformat()
    for bid, st, sid in ((101, "TX", 1), (401, "OH", 4), (402, "OH", 4)):
        state.defer_bill(conn, bid, st, sid, 0, stamp)
    conn.commit()
    lists = {1: _ml("TX", [101, 103]), 4: _ml("OH", [401, 402])}
    r, order = _collect(monkeypatch, conn, [("OH", 4), ("TX", 1)], lists, budget=2)
    assert order == [101, 401]                  # TX holds the oldest row, so it runs first
    rows = _queue(conn)
    assert set(rows) == {103, 402}
    assert (rows[402]["deferrals"], rows[402]["budget_min"]) == (2, 2)
    assert (rows[103]["deferrals"], rows[103]["budget_min"]) == (1, None)
    assert (r["TX/1"]["queued"], r["OH/4"]["queued"]) == (1, 1)


def test_a_held_bill_then_fresh_bills_spend_what_the_hold_leaves(monkeypatch, clock):
    """The hold's slot is given up when its bill is reached, so fresh bills after it in
    the same list take the rest of the budget."""
    conn = _conn()
    state.defer_bill(conn, 101, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    _, order = _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102, 103])},
                        budget=3)
    assert order == [101, 102, 103] and _queue(conn) == {}


def test_rows_of_sessions_not_polled_hold_no_slot(monkeypatch, clock):
    conn = _conn()
    _collect(monkeypatch, conn, [("GA", 2)], {2: _ml("GA", [201])}, budget=0)
    _, order = _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101])}, budget=1)
    assert order == [101] and set(_queue(conn)) == {201}


def test_a_held_row_its_list_no_longer_lists_holds_nothing(monkeypatch, clock):
    """Of the running target's own rows only those its list still holds as changed are
    held, so a bill gone from the list doesn't cost a fresh bill its getBill."""
    conn = _conn()
    state.defer_bill(conn, 109, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    r, order = _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101])}, budget=1)
    assert order == [101] and r["TX/1"]["pruned"] == 1 and _queue(conn) == {}


@pytest.mark.parametrize("n, budgets, fetched", [
    (600, [500, 243], [500, 100]),
    (600, [243, 243, 243], [243, 243, 114]),
    (1000, [243] * 5, [243, 243, 243, 243, 28]),
])
def test_a_storm_drains_first_in_first_out(monkeypatch, clock, n, budgets, fetched):
    conn = _conn()
    ids = list(range(10_000, 10_000 + n))
    lists = {1: _ml("TX", ids)}
    got, start = [], 0
    for b in budgets:
        _, order = _collect(monkeypatch, conn, [("TX", 1)], lists, budget=b)
        assert len(order) <= b
        assert order == ids[start:start + len(order)]    # first in, first out
        start += len(order)
        got.append(len(order))
        line = _line(_queue(conn))
        assert [x[0] for x in line] == ids[start:]
        assert cv.state_queue_findings(conn, POLL_DAYS[0].isoformat()) == []
    assert got == fetched and _queue(conn) == {}


def test_a_redeferral_keeps_its_place_and_first_stamp(monkeypatch, clock):
    conn = _conn()
    clock(POLL_DAYS[0])
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102, 103])}, budget=1)
    first = _queue(conn)
    assert _line(first) == [(102, 1, 0, 1), (103, 2, 1, 1)]
    assert {first[b]["budget_min"] for b in first} == {None}
    clock(POLL_DAYS[1])
    lists = {1: _ml("TX", [101, 102, 103], hashes={102: "moved", 103: "moved"})}
    _collect(monkeypatch, conn, [("TX", 1)], lists, budget=0)
    again = _queue(conn)
    for b in (102, 103):
        assert (again[b]["seq"], again[b]["ahead"]) == (first[b]["seq"], first[b]["ahead"])
        assert again[b]["first_queued_at"] == POLL_DAYS[0].isoformat()
        assert again[b]["last_seen_at"] == POLL_DAYS[1].isoformat()
        assert (again[b]["deferrals"], again[b]["budget_min"]) == (2, 0)


def test_a_redeferral_keeps_the_smallest_budget():
    conn = _conn()
    for budget in (7, 100, 243):
        state.defer_bill(conn, 5, "TX", 1, budget, "2026-12-29T12:00:00+00:00")
    row = _queue(conn)[5]
    assert (row["deferrals"], row["budget_min"]) == (3, 100)   # the first deferral's 7 aside


def test_the_hold_takes_places_in_line_across_targets(monkeypatch, clock):
    """TX holds the oldest row and a younger one, OH the second oldest: the hold at TX's
    start is the two oldest of both, so OH's row is fetched before TX's younger one."""
    conn = _conn()
    stamp = POLL_DAYS[0].isoformat()
    for bid, st, sid in ((101, "TX", 1), (401, "OH", 4), (102, "TX", 1)):
        state.defer_bill(conn, bid, st, sid, 0, stamp)
    conn.commit()
    lists = {1: _ml("TX", [101, 102]), 4: _ml("OH", [401])}
    _, order = _collect(monkeypatch, conn, [("TX", 1), ("OH", 4)], lists, budget=2)
    assert order == [101, 401] and set(_queue(conn)) == {102}


def test_a_held_bill_listed_twice_spends_its_hold_once(monkeypatch, clock):
    """A bill with no change_hash passes the gate every time it's listed. Its hold is spent
    the first time, so the run never charges more than its budget."""
    conn = _conn()
    state.defer_bill(conn, 101, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    ml = _ml("TX", [101, 101, 102])
    for k, v in ml["masterlist"].items():
        if k != "session" and v["bill_id"] == 101:
            v["change_hash"] = None
    _, order = _collect(monkeypatch, conn, [("TX", 1)], {1: ml}, budget=2)
    assert order == [101, 101] and set(_queue(conn)) == {102}


def test_a_held_row_back_at_its_stored_hash_holds_nothing(monkeypatch, clock):
    conn = _conn()
    state.remember_hash(conn, 101, "stored")
    state.defer_bill(conn, 101, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    r, order = _collect(monkeypatch, conn, [("TX", 1)],
                        {1: _ml("TX", [101, 102], hashes={101: "stored"})}, budget=1)
    assert order == [102] and r["TX/1"]["pruned"] == 1 and _queue(conn) == {}


def test_the_oldest_owed_is_the_earliest_first_stamp(monkeypatch, clock):
    conn = _conn()
    clock(POLL_DAYS[0])
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [102])}, budget=0)
    clock(POLL_DAYS[1])
    meter = state.UsageMeter()
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [102, 103])}, budget=0, meter=meter)
    assert meter.deferred_bills == 2 and meter.deferred_oldest == POLL_DAYS[0].isoformat()


def test_a_held_row_filtered_out_of_the_election_bills_holds_nothing(monkeypatch, clock):
    conn = _conn()
    state.defer_bill(conn, 101, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    lists = {1: _ml("TX", [101, 102], titles={101: "Relating to fishing licenses"})}
    r, order = _collect(monkeypatch, conn, [("TX", 1)], lists, budget=1)
    assert order == [102] and r["TX/1"]["pruned"] == 1 and _queue(conn) == {}


def test_the_hold_counts_only_targets_still_to_run(monkeypatch, clock):
    """At OH's start the hold is over OH alone: TX has run, and OH's own gone row holds
    nothing, so OH's fresh bill takes the slot TX left."""
    conn = _conn()
    for bid, st, sid in ((101, "TX", 1), (401, "OH", 4)):
        state.defer_bill(conn, bid, st, sid, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    _, order = _collect(monkeypatch, conn, [("TX", 1), ("OH", 4)],
                        {1: _ml("TX", [101]), 4: _ml("OH", [402])}, budget=2)
    assert order == [101, 402] and _queue(conn) == {}


def test_a_failed_getbills_text_scrubs_every_credential(monkeypatch, clock):
    token = "turso-fixture-token-0123456789"
    monkeypatch.setenv("TURSO_AUTH_TOKEN", token)
    conn = _conn()
    boom = common.HttpError(500, BASE, f"boom {token} for {KEY}")
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101])}, budget=1,
             getbill=lambda bid: boom)
    assert _queue(conn)[101]["last_error"] == "HTTP 500 boom [redacted] for [redacted]"


# --- a failed getBill ----------------------------------------------------------------


NOT_FOUND = {"status": "ERROR", "alert": {"message": f"Bill not found\n{KEY}"}}


def test_a_failed_getbill_keeps_its_place_and_counts_its_failure(monkeypatch, clock):
    conn = _conn()
    state.defer_bill(conn, 101, "TX", 1, 0, POLL_DAYS[0].isoformat())
    state.defer_bill(conn, 100, "TX", 1, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    fail = lambda bid: NOT_FOUND if bid in (101, 102) else None  # noqa: E731
    lists = {1: _ml("TX", [101, 102])}
    r, order = _collect(monkeypatch, conn, [("TX", 1)], lists, budget=5, getbill=fail)
    assert order == [101, 102] and r["TX/1"]["errors"] == 2
    rows = _queue(conn)
    want = run_signals.scrub(f"status=ERROR Bill not found\n{KEY}", (KEY,), escape=True)
    assert KEY not in want and "\n" not in want
    assert (rows[101]["seq"], rows[101]["deferrals"], rows[101]["errors"],
            rows[101]["last_error"]) == (1, 1, 1, want)            # kept its place
    assert (rows[102]["seq"], rows[102]["ahead"], rows[102]["deferrals"],
            rows[102]["errors"]) == (3, 2, 0, 1)                    # a fresh bill takes one
    assert 100 not in rows                                          # gone from the list
    clock(POLL_DAYS[1])
    meter = state.UsageMeter()
    _collect(monkeypatch, conn, [("TX", 1)], lists, budget=5, getbill=fail, meter=meter)
    rows = _queue(conn)
    assert (rows[101]["seq"], rows[101]["errors"]) == (1, 2)
    assert rows[101]["last_seen_at"] == POLL_DAYS[1].isoformat()
    assert [(b, label, n) for b, label, n, _ in meter.failed_bills] == [
        (101, "TX/1", 2), (102, "TX/1", 2)]


def test_the_deferred_line_names_each_bill_holding_a_failure(run):
    sessions = {"TX": [_session("TX", 9000)]}
    fake = Legi({9000: _ml("TX", [101, 102])}, sessions,
                getbill=lambda bid: NOT_FOUND if bid == 101 else None)
    for day in POLL_DAYS[:2]:
        rc, out, err = run(fake, day, budget=5, states=("TX",))
    assert rc == 0 and KEY not in out + err
    assert ("DEFERRED state: getBill failed for bill 101 (TX/9000), 2 failure(s) since it was "
            "first owed, the last status=ERROR Bill not found\\n[redacted]; it keeps its place "
            "in line") in out
    assert "getBill failed for bill 101 (TX/9000), 2 failure(s)" in _deferred_row(run.conn)
    assert "1 bill error(s)" in out


# --- the prune -----------------------------------------------------------------------


def test_a_list_read_to_its_end_prunes_rows_it_no_longer_owes(monkeypatch, clock):
    conn = _conn()
    state.remember_hash(conn, 102, "stored")
    conn.commit()
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102, 103])}, budget=0)
    assert set(_queue(conn)) == {101, 102, 103}
    lists = {1: _ml("TX", [101, 102], titles={101: "Relating to fishing licenses"},
                    hashes={102: "stored"})}       # 101 filtered out, 102 back, 103 gone
    r, order = _collect(monkeypatch, conn, [("TX", 1)], lists, budget=5)
    assert order == [] and r["TX/1"]["pruned"] == 3 and _queue(conn) == {}


CAP_BODY = {"status": "ERROR", "alert": {"message": "Monthly query limit reached"}}


def test_a_stopped_list_prunes_nothing_after_the_stop(monkeypatch, clock):
    conn = _conn()
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102, 103])}, budget=0)
    before = _queue(conn)
    r, order = _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102, 103])},
                        budget=5, getbill=lambda bid: CAP_BODY if bid == 102 else None)
    assert order == [101, 102]
    after = _queue(conn)
    assert set(after) == {102, 103} and after[102] == before[102] and after[103] == before[103]


def test_a_failed_or_refused_list_prunes_nothing(monkeypatch, clock):
    conn = _conn()
    _collect(monkeypatch, conn, [("TX", 1)], {1: _ml("TX", [101, 102])}, budget=0)
    before = _queue(conn)
    _collect(monkeypatch, conn, [("TX", 1)], {1: RuntimeError("503 upstream")}, budget=5)
    assert _queue(conn) == before
    foreign = _ml("TX", [101, 102])
    for k, v in foreign["masterlist"].items():
        if k != "session":
            v["url"] = v["url"].replace("/TX/", "/OK/")
    r, order = _collect(monkeypatch, conn, [("TX", 1)], {1: foreign}, budget=5)
    assert r["TX/1"]["error_msg"].startswith("refused:") and order == []
    assert _queue(conn) == before


# --- a discarded batch ---------------------------------------------------------------


def _discard_oh(monkeypatch, on):
    """OH's write fails on bill `on`, after every bill before it was fetched and written."""
    real = state.upsert_state_bill

    def upsert(conn, bill, raw, st):
        if st == "OH" and raw.get("bill_id") == on:
            raise RuntimeError("stream not found")
        return real(conn, bill, raw, st)
    monkeypatch.setattr(state, "upsert_state_bill", upsert)


def test_a_discarded_batch_sends_its_fetched_rows_to_the_back(monkeypatch, clock):
    """OH owes the two oldest rows, spends the budget on them, and its batch is discarded
    every run. Its fetched rows go behind the run's own deferrals, so TX's bills are fetched
    on the next run; kept at their places, they'd lead and spend the budget every run."""
    conn = _conn()
    for _ in range(2):
        _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401, 402])}, budget=0)
    assert {r["budget_min"] for r in _queue(conn).values()} == {0}
    _discard_oh(monkeypatch, on=402)
    orders = []
    for n in range(1, 3):
        lists = {1: _ml("TX", [101, 102], n, churn={101, 102}), 4: _ml("OH", [401, 402])}
        r, order = _collect(monkeypatch, conn, [("TX", 1), ("OH", 4)], lists, budget=2)
        orders.append(order)
        if n == 1:
            assert "batch discarded" in r["OH/4"]["error_msg"]
            assert r["OH/4"]["error_msg"].endswith(
                "; 2 fetched queued bill(s) sent to the back of the line")
            rows = _queue(conn)
            assert _line(rows) == [(101, 3, 2, 1), (102, 4, 3, 1), (401, 5, 3, 0),
                                   (402, 6, 3, 0)]
            assert {rows[b]["budget_min"] for b in (401, 402)} == {None}
    assert orders == [[401, 402], [101, 102]]
    assert conn.execute("SELECT COUNT(*) FROM items WHERE source_url LIKE '%/OH/%'"
                        ).fetchone()[0] == 0


def test_a_failed_send_back_keeps_the_rows_and_the_run(monkeypatch, clock):
    conn = _conn()
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401])}, budget=0)
    before = _queue(conn)
    _discard_oh(monkeypatch, on=401)

    def boom(*a, **k):
        raise RuntimeError("stream gone again")
    monkeypatch.setattr(state, "send_back", boom)
    r, order = _collect(monkeypatch, conn, [("OH", 4), ("TX", 1)],
                        {4: _ml("OH", [401]), 1: _ml("TX", [101])}, budget=5)
    assert order == [401, 101]
    assert r["OH/4"]["error_msg"].endswith(
        "; putting back its 0 queue write(s) and sending its 1 fetched queued bill(s) to the "
        "back failed too: stream gone again")
    assert _queue(conn) == before
    assert state.seen_hash(conn, 101) == "101-fixed"               # TX durable


def test_a_discarded_batch_makes_its_deferrals_again(monkeypatch, clock):
    """OH owes 401, whose write fails every run, and the hold defers fresh 402 behind it. The
    discard takes 402's new row with it. Made again after the loop, 402 takes its place
    ahead of the moved 401 and is fetched the next run, so the two take turns. Without the
    replay 402 never held a row and was deferred on every run."""
    conn = _conn()
    state.defer_bill(conn, 401, "OH", 4, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    _discard_oh(monkeypatch, on=401)
    orders = []
    for n in range(1, 5):
        lists = {4: _ml("OH", [402, 401], n, churn={402})}
        r, order = _collect(monkeypatch, conn, [("OH", 4)], lists, budget=1)
        orders.append(order)
        if n == 1:
            assert r["OH/4"]["error_msg"].endswith(
                "; 1 queue write(s) made again, 1 fetched queued bill(s) sent to the back of "
                "the line")
            assert _line(_queue(conn)) == [(402, 2, 1, 1), (401, 3, 1, 0)]
    assert orders == [[401], [402], [401], [402]]


def test_a_discarded_batch_keeps_its_failure_counts(monkeypatch, clock):
    conn = _conn()
    state.defer_bill(conn, 401, "OH", 4, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    _discard_oh(monkeypatch, on=401)
    fail = lambda bid: NOT_FOUND if bid == 403 else None  # noqa: E731
    want = run_signals.scrub(f"status=ERROR Bill not found\n{KEY}", (KEY,), escape=True)
    for n in (1, 2):
        meter = state.UsageMeter()
        _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [403, 401])}, budget=2,
                 getbill=fail, meter=meter)
        row = _queue(conn)[403]
        assert (row["errors"], row["last_error"], row["deferrals"]) == (n, want, 0)
        assert [(b, k) for b, _, k, _ in meter.failed_bills] == [(403, n)]


def test_the_put_back_commits_on_its_own(monkeypatch, clock):
    """Its own commit: the ledger's commit after it, which would carry the moves too, is
    stood down here."""
    monkeypatch.setattr(state, "record_spend_or_warn", lambda *a, **k: None)
    conn = _conn()
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401])}, budget=0)
    _discard_oh(monkeypatch, on=401)
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401])}, budget=1)
    assert not conn.in_transaction
    assert _queue(conn)[401]["deferrals"] == 0                  # sent to the back, restarted


def test_a_put_back_failing_part_way_moves_nothing(monkeypatch, clock):
    conn = _conn()
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401, 402])}, budget=0)
    before = _queue(conn)
    _discard_oh(monkeypatch, on=402)
    real = state.send_back

    def half(conn_, bid, stamp):
        if bid == 402:
            raise RuntimeError("stream gone again")
        return real(conn_, bid, stamp)
    monkeypatch.setattr(state, "send_back", half)
    _collect(monkeypatch, conn, [("OH", 4)], {4: _ml("OH", [401, 402])}, budget=2)
    conn.commit()
    assert _queue(conn) == before


# --- the plan ------------------------------------------------------------------------


def _store(conn, st, sessions, marker_fp=None):
    for s in sessions:
        state.upsert_session(conn, st, s, "2026-12-01T00:00:00+00:00")
        if marker_fp is not None:
            conn.execute("UPDATE state_sessions SET masterlist_hash = ? WHERE session_id = ?",
                         (state.done_marker(s["dataset_hash"], marker_fp), s["session_id"]))
    conn.commit()


def test_an_adjourned_session_owing_bills_is_planned_with_its_marker_equal():
    conn = _conn()
    _store(conn, "TX", [_session("TX", 2160, sine_die=1)], marker_fp="fp")
    targets, notes = state.plan_targets(conn, ["TX"], SUN, "fp")
    assert targets == [] and notes == ["TX/2160: adjourned, dataset_hash unmoved; zero calls"]
    state.defer_bill(conn, 7, "TX", 2160, 0, "2026-12-29T12:00:00+00:00")
    conn.commit()
    targets, notes = state.plan_targets(conn, ["TX"], SUN, "fp")
    assert [(t.session_id, t.why, [q.bill_id for q in t.queued]) for t in targets] == [
        (2160, "adjourned, 1 owed", [7])]
    assert notes == ["getBill queue: 1 owed, 1 on this run's master lists, 0 waiting on "
                     "sessions not polled this slot"]


def test_sun_mon_leave_active_rows_waiting():
    conn = _conn()
    _store(conn, "PA", [_session("PA", 2192)])
    for bid in (8, 9):
        state.defer_bill(conn, bid, "PA", 2192, 0, "2026-12-29T12:00:00+00:00")
    conn.commit()
    for now in (SUN, MON):
        targets, notes = state.plan_targets(conn, ["PA"], now)
        assert targets == [] and notes == [
            "PA/2192: active; Sun/Mon slot, skip (2 owed)",
            "getBill queue: 2 owed, 0 on this run's master lists, 2 waiting on sessions not "
            "polled this slot"]
    targets, _ = state.plan_targets(conn, ["PA"], TUE)
    assert [q.bill_id for q in targets[0].queued] == [8, 9]


def test_owed_targets_run_first_and_the_rest_keep_plan_order():
    conn = _conn()
    for st, sid in (("TX", 1), ("GA", 2), ("FL", 3), ("OH", 4)):
        _store(conn, st, [_session(st, sid)])
    state.defer_bill(conn, 40, "OH", 4, 0, "2026-12-29T12:00:00+00:00")
    state.defer_bill(conn, 20, "GA", 2, 0, "2026-12-29T12:00:00+00:00")
    conn.commit()
    targets, _ = state.plan_targets(conn, ["TX", "GA", "FL", "OH"], TUE)
    assert [t.state for t in targets] == ["OH", "GA", "TX", "FL"]


def test_sunday_serves_an_adjourned_session_and_names_the_active_one_waiting(run):
    sessions = {"TX": [_session("TX", 9000, sine_die=1)], "OH": [_session("OH", 9001)]}
    lists = {9000: _ml("TX", [101, 102]), 9001: _ml("OH", [401])}
    run(Legi(lists, sessions), POLL_DAYS[4], budget=0)          # Saturday: all three wait
    assert set(_queue(run.conn)) == {101, 102, 401}
    fake = Legi(lists, sessions)
    rc, out, _ = run(fake, SUN, budget=1)
    assert fake.ops("getMasterList") == [9000] and fake.ops("getBill") == [101]
    rows = _queue(run.conn)
    assert (rows[102]["deferrals"], rows[401]["deferrals"]) == (2, 1)
    assert "OH/9001: active; Sun/Mon slot, skip (1 owed)" in out
    assert _deferred_row(run.conn).endswith("; owed and not polled this slot: OH/9001 (1)")


def test_a_session_marked_done_holds_no_row(run):
    sessions = {"TX": [_session("TX", 9000, sine_die=1)]}
    lists = {9000: _ml("TX", [101, 102])}
    marker = lambda: run.conn.execute(                        # noqa: E731
        "SELECT masterlist_hash FROM state_sessions WHERE session_id = 9000").fetchone()[0]
    run(Legi(lists, sessions), POLL_DAYS[0], budget=1, states=("TX",))
    assert marker() is None and set(_queue(run.conn)) == {102}  # cut by the budget: not done
    run(Legi(lists, sessions), POLL_DAYS[1], budget=1, states=("TX",))
    assert marker() is not None and _queue(run.conn) == {}       # paid: done, no row
    fake = Legi(lists, sessions)
    _, out, _ = run(fake, POLL_DAYS[2], budget=1, states=("TX",))
    assert fake.ops("getMasterList") == [] and "zero calls" in out


def test_a_state_target_carries_its_rows():
    conn = _conn()
    state.defer_bill(conn, 501, "NC", None, 0, "2026-12-29T12:00:00+00:00")
    conn.commit()
    targets, _ = state.plan_targets(conn, ["NC"], TUE)
    assert [(t.state, t.session_id, [q.bill_id for q in t.queued]) for t in targets] == [
        ("NC", None, [501])]


class _FailNextCommit(_NoClose):
    armed = False

    def commit(self):
        if _FailNextCommit.armed:
            _FailNextCommit.armed = False
            raise RuntimeError("Hrana: stream not found")
        return self._raw.commit()


def test_a_strand_commit_that_fails_costs_its_stamps_alone(run, monkeypatch):
    """The strand pass commits inside its guard: a commit that fails there is recovered,
    and the plan's reads and the run go on."""
    lists = {9001: _ml("OH", [401]), 9101: _ml("OH", [])}
    run(Legi(lists, {"OH": [_session("OH", 9001)]}), POLL_DAYS[0], budget=0, states=("OH",))
    monkeypatch.setattr(db, "connect", lambda *a, **k: _FailNextCommit(run.conn))
    real = state.strand_rows

    def strand_then_arm(conn, states, stamp):
        out = real(conn, states, stamp)
        _FailNextCommit.armed = True
        return out
    monkeypatch.setattr(state, "strand_rows", strand_then_arm)
    gone = {"OH": [_session("OH", 9001, sine_die=1, prior=1), _session("OH", 9101)]}
    fake = Legi(lists, gone)
    rc, _, err = run(fake, POLL_DAYS[1], budget=5, states=("OH",))
    assert rc == 0 and "WARN getBill queue: the stranded rows were not read" in err
    assert fake.ops("getMasterList") == [9101]
    assert _queue(run.conn)[401]["stranded_at"] is None


def test_a_failing_strand_pass_costs_its_stamps_alone(run, monkeypatch):
    lists = {9001: _ml("OH", [401]), 9101: _ml("OH", [])}
    run(Legi(lists, {"OH": [_session("OH", 9001)]}), POLL_DAYS[0], budget=0, states=("OH",))
    real = state.strand_rows

    def strand_then_die(conn, states, stamp):
        real(conn, states, stamp)
        raise RuntimeError("stream not found")
    monkeypatch.setattr(state, "strand_rows", strand_then_die)
    gone = {"OH": [_session("OH", 9001, sine_die=1, prior=1), _session("OH", 9101)]}
    fake = Legi(lists, gone)
    rc, _, err = run(fake, POLL_DAYS[1], budget=5, states=("OH",))
    assert rc == 0 and "WARN getBill queue: the stranded rows were not read" in err
    assert fake.ops("getMasterList") == [9101]
    assert _queue(run.conn)[401]["stranded_at"] is None


# --- stranded rows -------------------------------------------------------------------


def test_a_session_gone_prior_strands_then_drops_its_rows(run):
    lists = {9001: _ml("OH", [401]), 9101: _ml("OH", [])}
    run(Legi(lists, {"OH": [_session("OH", 9001)]}), POLL_DAYS[0], budget=0, states=("OH",))
    assert set(_queue(run.conn)) == {401}
    gone = {"OH": [_session("OH", 9001, sine_die=1, prior=1), _session("OH", 9101)]}
    _, out, _ = run(Legi(lists, gone), POLL_DAYS[1], budget=5, states=("OH",))
    row = _queue(run.conn)[401]
    assert row["stranded_at"] == POLL_DAYS[1].isoformat()
    # Red on the run that stamped it, whose start precedes the stamp; quiet on the next.
    started = utc(2026, 12, 30, 11, 50).isoformat()
    assert cv.state_queue_findings(run.conn, started) == [
        ("state", "stranded", "1 owed bill(s) stranded, no session this project polls can pay "
                              "them, and the next state run drops them: 401 (OH/9001)")]
    assert cv.state_queue_findings(run.conn, utc(2026, 12, 30, 18, 0).isoformat()) == []
    assert ("getBill queue: stranded, no polled session can pay them: 401 (OH/9001: its "
            "session went prior)") in out
    assert "getBill queue: 1 owed" not in out                   # read after the strand pass
    assert state.read_queue(run.conn) == []                     # owed nowhere
    _, out, _ = run(Legi(lists, gone), POLL_DAYS[2], budget=5, states=("OH",))
    assert _queue(run.conn) == {}
    assert cv.state_queue_findings(run.conn, started) == []
    assert "401 (OH/9001: its session went prior), dropped" in out


def test_a_state_row_moves_onto_its_one_current_session_and_keeps_its_place():
    conn = _conn()
    for bid, st in ((501, "NC"), (601, "PA")):
        state.defer_bill(conn, bid, st, None, 0, "2026-12-29T12:00:00+00:00")
    _store(conn, "NC", [_session("NC", 2309), _session("NC", 2189, sine_die=1, prior=1)])
    _store(conn, "PA", [_session("PA", 2312), _session("PA", 2313)])
    stamped, dropped, moved = state.strand_rows(conn, ["NC", "PA"], "2026-12-30T12:00:00+00:00")
    assert stamped == [] and dropped == []
    assert moved == ["501 (NC: onto NC/2309, its current session)",
                     "601 (PA: 2 current sessions, so it leaves the line and comes back changed "
                     "under its own)"]
    rows = _queue(conn)
    assert set(rows) == {501} and (rows[501]["session_id"], rows[501]["seq"]) == (2309, 1)
    assert rows[501]["stranded_at"] is None


def test_a_stamp_whose_reason_has_gone_is_cleared_and_the_rest_drop():
    conn = _conn()
    for bid, st, sid in ((503, "GA", 2), (504, "OH", 77), (505, "TX", None)):
        state.defer_bill(conn, bid, st, sid, 0, "2026-12-29T12:00:00+00:00")
    _store(conn, "GA", [_session("GA", 2)])
    _store(conn, "OH", [_session("OH", 4)])
    _store(conn, "TX", [_session("TX", 2160, sine_die=1, prior=1)])
    stamped, dropped, _ = state.strand_rows(conn, ["OH", "TX"], "2026-12-30T12:00:00+00:00")
    assert stamped == ["503 (GA/2: its state is no longer watched)",
                       "504 (OH/77: its session is gone from LegiScan's list)",
                       "505 (TX: every stored session is prior)"] and dropped == []
    stamped, dropped, _ = state.strand_rows(conn, ["GA", "OH", "TX"],
                                            "2026-12-31T12:00:00+00:00")   # GA watched again
    assert stamped == [] and dropped == ["504 (OH/77: its session is gone from LegiScan's list)",
                                         "505 (TX: every stored session is prior)"]
    row = _queue(conn)[503]
    assert set(_queue(conn)) == {503} and row["stranded_at"] is None and row["seq"] == 1


def test_a_redeferral_unstrands_and_rehomes_its_row():
    conn = _conn()
    state.defer_bill(conn, 501, "NC", None, 0, "2026-12-29T12:00:00+00:00")
    conn.execute("UPDATE state_deferred SET stranded_at = 'x' WHERE bill_id = 501")
    state.defer_bill(conn, 501, "NC", 2309, 5, "2026-12-30T12:00:00+00:00")
    row = _queue(conn)[501]
    assert (row["session_id"], row["stranded_at"], row["seq"], row["deferrals"]) == (
        2309, None, 1, 2)


def test_a_failed_getbill_unstrands_and_rehomes_its_row():
    conn = _conn()
    state.defer_bill(conn, 501, "NC", None, 0, "2026-12-29T12:00:00+00:00")
    conn.execute("UPDATE state_deferred SET stranded_at = 'x' WHERE bill_id = 501")
    state.fail_bill(conn, 501, "NC", 2309, "HTTP 503", "2026-12-30T12:00:00+00:00")
    row = _queue(conn)[501]
    assert (row["session_id"], row["stranded_at"], row["seq"], row["errors"]) == (2309, None, 1, 1)


def test_a_fetch_deletes_its_row_by_bill_id(monkeypatch, clock):
    conn = _conn()
    state.defer_bill(conn, 501, "NC", None, 0, POLL_DAYS[0].isoformat())
    conn.commit()
    _, order = _collect(monkeypatch, conn, [("NC", 2309)], {2309: _ml("NC", [501])}, budget=1)
    assert order == [501] and _queue(conn) == {}


# --- the table -----------------------------------------------------------------------


def test_schema_declares_state_deferred_with_the_columns_its_writers_name():
    conn = _conn()
    cols = [r[1] for r in conn.execute("PRAGMA table_info(state_deferred)").fetchall()]
    assert cols == ["bill_id", "state", "session_id", "seq", "ahead", "deferrals", "budget_min",
                    "errors", "last_error", "first_queued_at", "last_seen_at", "stranded_at"]
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE tbl_name = 'state_deferred' "
                        "AND type = 'index' AND name NOT LIKE 'sqlite_autoindex%'"
                        ).fetchone()[0] == 0


# --- the Verdict's bound -------------------------------------------------------------


def _row(conn, bill_id, ahead, deferrals, budget_min, stranded_at=None, sid=2190, errors=0,
         last_error=None):
    conn.execute(
        "INSERT INTO state_deferred (bill_id, state, session_id, seq, ahead, deferrals, "
        "budget_min, errors, last_error, first_queued_at, last_seen_at, stranded_at) VALUES "
        "(?, 'OH', ?, ?, ?, ?, ?, ?, ?, 'x', 'x', ?)",
        (bill_id, sid, bill_id, ahead, deferrals, budget_min, errors, last_error, stranded_at))


@pytest.mark.parametrize("ahead, deferrals, budget_min, red", [
    (0, 1, None, False),        # one deferral, before any re-deferral
    (0, 2, 2, True),            # the probe's tail bill on its second deferral
    (1, 2, 2, True),            # floor(1 / 2) = 0: one ahead buys no extra run
    (2, 2, 2, False),           # floor(2 / 2) = 1
    (300, 3, 243, True),        # floor, not ceil: 1 + 1 = 2 < 3
    (600, 3, 243, False),       # 1 + 2 = 3
    (756, 4, 243, False),       # the 1,000-bill storm's last rows
    (0, 9, 0, False),           # a budget of 0 is proration, never a rotation
])
def test_the_bound_reads_red_past_it_and_quiet_within(ahead, deferrals, budget_min, red):
    conn = _conn()
    _row(conn, 7, ahead, deferrals, budget_min)
    conn.commit()
    got = cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00")
    assert [f[:2] for f in got] == ([("state", "rotation")] if red else [])


def test_a_standing_failure_reds_the_bills_behind_it_and_the_red_names_it(monkeypatch, clock):
    """The review's case (2026-12-22): a budget of 243 and an 800-bill backlog, bill 10000's
    getBill failing every run. Ruling 1 keeps it at the head of the line, so the line drains
    242 bills a run against a bound worked at 243, and bill 10727 reads red on run 3. Those
    reds land as built, and the red names the failing row ahead of it with its count and
    last error off state_deferred (ruled, Corey, 2026-12-22)."""
    conn = _conn()
    ids = list(range(10_000, 10_800))
    fail = lambda bid: NOT_FOUND if bid == 10_000 else None  # noqa: E731
    lists = {1: _ml("TX", ids)}
    got = []
    for day in POLL_DAYS[:3]:
        clock(day)
        _, order = _collect(monkeypatch, conn, [("TX", 1)], lists, budget=243, getbill=fail)
        assert len(order) == 243 and order[0] == 10_000
        got.append(cv.state_queue_findings(conn, day.isoformat()))
    assert got[:2] == [[], []]
    err = run_signals.scrub(f"status=ERROR Bill not found\n{KEY}", (KEY,), escape=True)
    assert KEY not in err and "\n" not in err
    assert got[2] == [("state", "rotation",
                       "1 queued bill(s) passed over past their rotation, deferrals > 1 + "
                       "floor(ahead / budget_min), with 1 row(s) holding a failed getBill "
                       "ahead of the last of them in line: 10000 (TX/1), 3 failure(s), the "
                       f'last "{err}"; the bills passed over: 10727 (TX/1) deferred 3 times '
                       "against 2, 485 ahead at a budget of 243")]
    assert cv.scrubbed(got[2]) == got[2]                     # the log and the issue, whole
    row = _queue(conn)[10_000]
    assert (row["seq"], row["deferrals"], row["errors"]) == (1, 0, 3)


def test_the_rotation_red_names_ten_of_each_list_with_its_full_count():
    """Twelve failing rows ahead of twelve red bills: each list names its first ten in line
    and its count. A failing row behind every red bill, or stranded, slows none of them and
    goes unnamed."""
    conn = _conn()
    for b in range(1, 13):
        _row(conn, b, 0, 0, None, errors=b, last_error=f"HTTP 500 down {b} " + "x" * 150)
    _row(conn, 13, 0, 0, None, stranded_at="2026-12-29T00:00:00+00:00", errors=4,
         last_error="stranded")
    for b in range(20, 32):
        _row(conn, b, 0, 2, 2)
    _row(conn, 40, 0, 0, None, errors=1, last_error="behind")
    conn.commit()
    fails = "; ".join(f'{b} (OH/2190), {b} failure(s), the last '
                      f'"{(f"HTTP 500 down {b} " + "x" * 150)[:160]}"' for b in range(1, 11))
    reds = "; ".join(f"{b} (OH/2190) deferred 2 times against 1, 0 ahead at a budget of 2"
                     for b in range(20, 30))
    got = cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00")
    assert got == [
        ("state", "rotation",
         "12 queued bill(s) passed over past their rotation, deferrals > 1 + floor(ahead / "
         "budget_min), with 12 row(s) holding a failed getBill ahead of the last of them in "
         f"line: the first 10 of 12, {fails}; the bills passed over: the first 10 of 12, "
         f"{reds}")]
    # Both lists reach the log and the issue whole, past the 300 characters other
    # findings keep (the review of the ruling's change, 2026-12-22).
    assert len(got[0][2]) > 2000 and cv.scrubbed(got) == got
    assert f"| state | rotation | {got[0][2]} |" in cv.body(got, "rid", "slot", "url")


def test_a_list_of_ten_names_all_ten_and_a_long_error_is_cut():
    conn = _conn()
    _row(conn, 1, 0, 0, None, errors=2, last_error="x" * 300)
    for b in range(20, 30):
        _row(conn, b, 0, 2, 2)
    conn.commit()
    [(_, _, text)] = cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00")
    reds = "; ".join(f"{b} (OH/2190) deferred 2 times against 1, 0 ahead at a budget of 2"
                     for b in range(20, 30))
    assert text == ("10 queued bill(s) passed over past their rotation, deferrals > 1 + "
                    "floor(ahead / budget_min), with 1 row(s) holding a failed getBill ahead "
                    "of the last of them in line: 1 (OH/2190), 2 failure(s), the last "
                    f'"{"x" * 160}"; the bills passed over: {reds}')


def test_the_last_error_is_quoted_with_its_own_quotes_turned_single():
    conn = _conn()
    _row(conn, 1, 0, 0, None, errors=1, last_error='HTTP 500 {"status": "ERROR"}')
    _row(conn, 2, 0, 2, 2)
    conn.commit()
    [(_, _, text)] = cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00")
    assert "the last \"HTTP 500 {'status': 'ERROR'}\"; the bills passed over: 2 " in text


def test_a_key_across_the_errors_cut_reaches_neither_the_log_nor_the_issue(monkeypatch):
    """A stored error from a writer whose env lacked a credential the Verdict step carries:
    the check scrubs before it cuts at 160, so no prefix of the key is left for scrubbed()
    and the issue step's scrub to miss (the second review of the ruling's change)."""
    import scrub
    secret = "PLANTEDKEY-" + "q" * 32
    for name in scrub.CREDENTIAL_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEGISCAN_API_KEY", secret)
    conn = _conn()
    _row(conn, 1, 0, 0, None, errors=1, last_error="y" * 140 + secret)
    _row(conn, 2, 0, 2, 2)
    conn.commit()
    got = cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00")
    issue = scrub.scrub_body(cv.body(got, "rid", "slot", "url"))
    for text in (got[0][2], cv.scrubbed(got)[0][2], issue):
        assert secret[:12] not in text and "PLANTEDKEY" not in text
    assert f'the last "{("y" * 140 + "[redacted]")[:160]}"' in got[0][2]


def test_every_other_finding_still_prints_at_300():
    long = "x" * 1000
    got = cv.scrubbed([("state", "stranded", long), ("litigation", "rotation", long),
                       ("state", run_signals.DEFERRED, long)])
    assert [len(ev) for _, _, ev in got] == [300, 300, 300]
    assert len(cv.scrubbed([("state", "rotation", long * 5)])[0][2]) == cv.QUEUE_EVIDENCE_MAX


def test_a_failing_row_among_the_red_bills_is_named_for_those_behind_it():
    """Bill 25 sits behind red bill 20 and ahead of red bill 30, so it can slow 30 and is
    named, as ahead of the last of them in line."""
    conn = _conn()
    _row(conn, 20, 0, 2, 2)
    _row(conn, 25, 0, 0, None, errors=1, last_error="HTTP 502")
    _row(conn, 30, 0, 2, 2)
    conn.commit()
    red = "(OH/2190) deferred 2 times against 1, 0 ahead at a budget of 2"
    assert cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00") == [
        ("state", "rotation", "2 queued bill(s) passed over past their rotation, deferrals > "
         "1 + floor(ahead / budget_min), with 1 row(s) holding a failed getBill ahead of "
         'the last of them in line: 25 (OH/2190), 1 failure(s), the last "HTTP 502"; the '
         f"bills passed over: 20 {red}; 30 {red}")]


def test_a_red_row_holding_a_failure_is_no_cause_of_its_own_red():
    conn = _conn()
    _row(conn, 5, 0, 2, 2, errors=1, last_error="HTTP 500")
    conn.commit()
    assert cv.state_queue_findings(conn, "2026-12-30T00:00:00+00:00") == [
        ("state", "rotation", "1 queued bill(s) passed over past their rotation, deferrals > "
         "1 + floor(ahead / budget_min): 5 (OH/2190) deferred 2 times against 1, 0 ahead at a "
         "budget of 2")]


def test_a_stranded_row_is_no_rotation_and_reds_only_on_its_own_run():
    conn = _conn()
    _row(conn, 7, 0, 9, 2, stranded_at="2026-12-30T12:00:00+00:00")
    conn.commit()
    assert [f[:2] for f in cv.state_queue_findings(conn, "2026-12-30T11:00:00Z")] == [
        ("state", "stranded")]
    assert [f[:2] for f in cv.state_queue_findings(conn, "2026-12-30T12:00:00+00:00")] == [
        ("state", "stranded")]                                  # stamped at the run's start
    assert cv.state_queue_findings(conn, "2026-12-30T12:00:01+00:00") == []


def test_the_state_checks_tolerate_a_database_without_the_table():
    import sqlite3
    assert cv.state_queue_findings(sqlite3.connect(":memory:"), "2026-12-30T00:00:00+00:00") == []


def test_the_verdict_orders_the_queue_reds_last():
    conn = _conn()
    _row(conn, 7, 0, 2, 2)
    _row(conn, 8, 0, 1, None, stranded_at="2026-12-30T12:00:00+00:00")
    conn.commit()
    got = cv.verdict(conn, "rid", cv.STATE_SLOT, "2026-12-30T11:00:00+00:00", "success",
                     now=utc(2026, 12, 30, 13, 0))
    assert [f[:2] for f in got if f[0] == "state"][-2:] == [("state", "rotation"),
                                                            ("state", "stranded")]
    assert [f[1] for f in got][-2:] == ["rotation", "stranded"]
