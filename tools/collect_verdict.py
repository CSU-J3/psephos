"""The collect run's verdict: turn the run red when a channel failed loudly (unit 99).

Invoked as a final step of `collect.yml` with `if: always()`, before the heartbeat. It
reads this run's `channel_runs` rows (written by every channel through
`run_signals.RunSignals.flush`, executive and news included since 2026-10-05, tracker_uw's
since 2026-12-20) and the receipts, and exits 1 -- turning the run red -- when any of these holds (Corey's rulings,
2026-09-28, and 2026-10-05 for the crashes):

  * a LOUD row this run: credential failure, missing secret, no OK replies, cut short
    (R2, R3, R5, R6), or failed -- the collector raised, and `run_signals.guarded` wrote
    its exception line;
  * a part of the collectors step exited non-zero and left no `failed` row: named with its
    exit and its log's last line, which the step keeps for every part, since one part's
    crash no longer stops the others;
  * an expected channel wrote NO row and did not crash: its collector never reached its
    flush;
  * a RECEIPT is stale (R9): the channel has not reached its source for more expected
    slots than its threshold -- legislation `bills.updated_at`, litigation
    `cases.status_checked_at` counted from its refresh's due time (2026-12-17), state its
    latest `ok` row -- or tracker_uw's last good parse, its newest `ok` row, is 24 hours old
    (Corey, 2026-12-20);
  * a planned deferral outlived its channel's rotation (R6): a pending docket's status
    refresh, or a queued state bill passed over past its bound (2026-12-22), or a queued
    state bill its session can no longer pay, on the run that found it so;
  * an earlier step of the job failed (R10: every red collect run comments), named, with
    the parts of the collectors step that failed or another step's last line where the
    step kept it (Corey, 2026-10-05, after a Turso drop in litigation was reported as "an
    earlier step ended failure" and went unread for a day and a half), and every failed
    step named, one line each (Corey, 2026-12-20);
  * the data commit did not reach origin: the commit step writes
    `$RUNNER_TEMP/data-commit-not-pushed` first, retries a raced push, and clears the
    marker only when a push lands or nothing is left to push, so a step that gives up or
    dies mid-repair leaves it. It is named here as its own finding, with the evidence line
    "data commit not pushed" (Corey, 2026-09-30, after the 00:17Z slot's commit was lost
    to a human push and the verdict named only the step).

It writes the comment body -- channel, class and evidence line per finding -- to
`$RUNNER_TEMP/collect-verdict.md`, which the issue step posts to the standing
`collect red` issue (R8). It WRITES NOTHING TO THE DATABASE, which is why it lives in
`tools/`, beside `coverage_audit`, the other scheduled read.

THE CHANNELS' THRESHOLDS ARE MEASURED, NOT CHOSEN. Each is a count of missed expected slots,
accepted only if it stays silent across the channel's whole recorded history outside
recorded incidents, and would have caught the 2026-09-16 Congress.gov outage within one day
(R9). The history and the figures are in docs/status.md, *Unit 99*. tracker_uw's 24 hours
is Corey's ruling of 2026-12-20, an age by the clock, and no measurement.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import db  # noqa: E402
import run_signals  # noqa: E402

STATE_SLOT = "17 6 * * *"          # collectors/state.py STATE_SLOT; pinned by a test

# R9: fire when the channel has missed MORE THAN this many expected slots in a row, the
# current run included. MEASURED 2026-09-28 over all 368 retained collect.yml logs and
# data/cases.json's history (docs/status.md, Unit 99):
#   legislation  scheduled runs; longest healthy gap 3 (08-06/07, the Turso 502), 1
#                otherwise. "More than 3" stays silent on all of it and fires on the 09-16
#                Congress.gov outage at its 4th failing run, 19h44m after the first.
#   litigation   scheduled runs AFTER THE REFRESH CAME DUE (Corey, 2026-12-17): the
#                receipt moves on a status refresh, which comes due
#                `status_refresh_hours` (20) after the last pass, and on a new docket's
#                first resolve, which `upsert_case` stamps; a run before the refresh came
#                due is no miss. A docket bound between passes starts a second refresh
#                cohort, and the receipt, a MAX, then dates from the later one, so a
#                stall in the earlier one reads up to a refresh period late. The rotation
#                check (R6) is its backstop until the receipt reads a stamp only the
#                refresh pass writes (Corey, 2026-12-17, owed). More than 1: red on the
#                second run after due without it. At even six-hour spacing that is the
#                run the old count ("more than 4" since the receipt, longest healthy
#                gap 4 on 08-11) went red on, 30 hours after the pass. It replaced that
#                count after 2026-12-16, when GitHub fired the 12-15 slots 14 to 22
#                hours late and caught up, five runs started inside one 20-hour gap and
#                49904112277 went red with litigation reaching CourtListener on every
#                one. MEASURED
#                2026-12-17 over the 494 scheduled runs from 08-13 (the 20h gate,
#                87be6cd) and data/cases.json's 369 snapshots since 08-10: every run that
#                started after the refresh came due moved the receipt, so this count read
#                0 on all 494, where the old one read 4 once in health and 5 once, on
#                49904112277.
#   state        DAYS, by the clock, since its one slot a day may never fire and a slot
#                that never fired leaves no run row to count: every day with a state run
#                had an OK reply, and the one day without a run (07-08, every run red)
#                was never followed by a second. One missed day is tolerated because
#                GitHub drops about one slot in forty; a dead key is loud on the state
#                run itself (NO OK REPLIES or CREDENTIAL FAILURE), so this is the backstop
#                for state not running at all.
# A dispatch is not an expected slot, and neither is an earlier attempt of this run: both
# leave `runs` rows (the heartbeat writes every run, keyed without the attempt), and
# counting them turned a healthy litigation day red at two dispatches (review, 2026-09-28).
RECEIPT_MISSED_MAX = {"legislation": 3, "litigation": 1, "state": 1}
# tracker_uw's lane goes red on a last good parse this old at the Verdict (Corey, 2026-12-20):
# by the clock, and on the parse alone, never the page's title, so a page that stops parsing
# for any reason reads red within a day. Its receipt is its newest `ok` row a collect.yml run
# wrote. A local run's parse never reaches the committed artifact, so its rows don't count.
# With no `ok` row yet the last good parse is older than tracker_uw's first row, which
# stands in as its bound, so a lane that has never parsed since it began writing rows still
# reads red a day on. The bound runs behind the rule once, after the push that began the
# rows, by however long the last parse before it preceded the first row. A parse whose
# row never landed reads unrecorded on its own run, and the receipt stays on the parse
# before it, which the evidence names as the last recorded one.
TRACKER_PARSE_MAX_HOURS = 24
# A state slot counts as missed once this long past 06:17Z has gone by without a receipt:
# the lane's slot-to-commit lag reached 7h31m on 2026-09-28, and 12h leaves room.
STATE_SLOT_FAR_EDGE_HOURS = 12
# State's receipt is its latest `ok` row and nothing else: it moves only when LegiScan
# answers (ruling 1b, Corey, 2026-09-28). A slot is EXCUSED from the missed-slot count by
# the `deferred` class: some state run between that slot and the next wrote `deferred`
# and no loud class. That run is the one its own ledger ceiling stopped before any request
# (proration, planned under R6), so a month at the ceiling stays quiet.
#  * Not a loud run: a share or mid-run ceiling deferral that follows a FAILED national
#    call also writes `deferred` with no `ok`, and its NO OK REPLIES makes it a miss.
#  * Any state run in the window, since channel_runs carries no slot: the slot's own, a
#    dispatch or a local one. Harmless: the ledger only grows within a month, so a run
#    that met the ceiling in the window means the slot's own run would have too.
#  * The slot's whole day, not its 12h far edge: a ceiling run landing late still excuses
#    its own slot rather than the next one's.
# Excused slots reset the count, as the old receipt did: RECEIPT_MISSED_MAX means misses
# IN A ROW, and two drops a fortnight apart in a ceiling month are not a dead lane.
# THE LIMIT, recorded: once the ceiling is hit, a key that dies mid-month is not seen
# until the next month's first state run, since no request is made to find out.
STATE_EXCUSED_CLASS = run_signals.DEFERRED

# R6: a pending docket whose status was last read longer ago than the refresh period plus
# this has outlived the refresh rotation. The pass takes the oldest first (40 a run, 37
# pending at d0133a4) and runs once a day on the 20h gate, so a capped row is first in
# line at the next pass: older than 20h + 24h means a whole pass went by without it.
# History (data/cases.json, 122 snapshot commits since 2026-08-10): the oldest pending
# check reached 24.5h once, under the old 24h gate, and 19.9h since the 20h gate.
REFRESH_ROTATION_HOURS = 24
# State's getBill queue has a rotation since 2026-12-22 (1a, docs/status.md, Unit 99 and
# the queue's entry): the budget serves the oldest owed bills first (collectors/state.py,
# held_head). Its figure falls out of that order. A bill deferred again sat outside the
# budget's hold when its run began, so at least that run's budget of older rows stood ahead
# of it, and every later arrival lines up behind it. A bill that took its place with
# `ahead` rows in line is therefore passed over at most floor(ahead / budget_min) more
# times, budget_min the smallest budget of those re-deferrals. The check reds a row past
# 1 + floor(ahead / budget_min) deferrals, class `rotation`. No fixed count of runs: a
# channel-level stand-in went red daily through a proration storm, which R6 names as
# planned. The bound holds on runs where every owed target lists, commits and isn't cut,
# and where no failing getBill ahead of the bill keeps its place. A discarded batch or a cut
# run can push a bill one deferral past it. A getBill failing every run keeps its place
# (ruling 1) and takes a slot of every run's hold, so the line drains a bill a run slower
# than the bound assumes and the bills behind it read red, more than one deferral past it
# at a small budget. Those reds land as built (Corey, 2026-12-22): the red comes when the
# failure costs something, and it carries its cause. It names first each row in line ahead
# of the last of the bills it reds that holds a failed getBill, with its count and last error
# off state_deferred, and each list in it names its first ten with the full count. ACCEPTED on
# the offline replay as its R9 (Corey, 2026-12-22): red on the old order, quiet under the
# queue and through 600- and 1,000-bill storms. History holds no deferral in 91 state runs,
# so "silent across history" holds trivially. A row its session can no longer pay reds
# once, class `stranded`, on the run that stamped it. Litigation's walk deferral stays with
# coverage_audit section 6 (1a).
# Its two lists of ten don't fit the 300 characters every other finding keeps when it
# prints, so the rotation red prints and posts to this length, room for both lists whole
# with each failing row's last error at 160 characters.
QUEUE_EVIDENCE_MAX = 4000

# The commit step's marker (collect.yml, "Commit data changes"); read from RUNNER_TEMP.
DATA_COMMIT_MARKER = "data-commit-not-pushed"

FINDING_ORDER = ("job", "commit", run_signals.FAILED, "unrecorded", run_signals.MISSING,
                 run_signals.CREDENTIAL, run_signals.NO_OK, run_signals.CUT, "receipt stale",
                 "rotation", "stranded")


def normalize(raw: str) -> str:
    """An ISO timestamp in `common.now_iso()`'s shape, so string comparison is time order
    (`Z` sorts above `.`; see scripts/write_heartbeat.normalize)."""
    return datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00")).astimezone(
        timezone.utc).isoformat()


def expected_channels(slot: str) -> tuple[str, ...]:
    """All five and tracker_uw, on every slot (Corey, 2026-10-05 and 2026-12-20): executive
    and news write their rows too, state writes a quiet `skipped` row off its slot, and
    tracker_uw writes `ok` or `unparsed`. `slot` is kept for callers."""
    return run_signals.RECORDED


def channel_crashes(runner_temp: str | None) -> list[tuple[str, int, str]]:
    """(channel, exit code, last line of its log) for each part of the collectors step
    that exited non-zero, in run order: the step keeps each one's exit at
    $RUNNER_TEMP/channels and its output at $RUNNER_TEMP/channel-<name>.log."""
    tmp = runner_temp or "."
    out = []
    for ln in _read(os.path.join(tmp, "channels")).splitlines():
        name, _, code = ln.strip().partition(" ")
        if name and code.strip().lstrip("-").isdigit() and int(code) != 0:
            log = _read(os.path.join(tmp, f"channel-{name}.log"))
            out.append((name, int(code), last_line(log)))
    return out


def this_run_rows(conn, rid: str) -> list:
    return conn.execute(
        "SELECT channel, class, evidence FROM channel_runs WHERE run_id = ? "
        "ORDER BY channel, class", (rid,)).fetchall()


def runs_after(conn, since: str, this_run: str, slot: str | None = None) -> int:
    """Earlier SCHEDULED runs that started after `since`, optionally only those on
    `slot`. Not a dispatch, and not this run: the heartbeat has not written this attempt
    yet, but it wrote an earlier attempt's row under the same id."""
    sql = ("SELECT COUNT(*) FROM runs WHERE started_at > ? AND slot <> 'dispatch' "
           "AND run_id <> ?")
    args: tuple = (since, this_run)
    if slot is not None:
        sql += " AND slot = ?"
        args += (slot,)
    return int(conn.execute(sql, args).fetchone()[0])


def missed_slots(conn, receipt: str, started_at: str, slot_filter: str | None,
                 this_slot: str, this_run: str) -> int:
    """Expected slots missed since the receipt, this run included when it is a scheduled
    slot that is expected and the receipt predates it."""
    n = runs_after(conn, receipt, this_run, slot_filter)
    if (receipt < started_at and this_slot not in ("dispatch", "")
            and (slot_filter is None or this_slot == slot_filter)):
        n += 1
    return n


def litigation_refresh_hours() -> float:
    """How long after a status refresh the next comes due: config's
    `status_refresh_hours`, the gate `collectors/litigation.py` passes to
    `refresh_status`."""
    return config.load_sources()["litigation"].get("status_refresh_hours", 24)


def litigation_receipt_due(receipt: str) -> str:
    """When the next status refresh came due after the receipt: the first moment a run
    could have moved it (Corey, 2026-12-17)."""
    return (datetime.fromisoformat(normalize(receipt))
            + timedelta(hours=litigation_refresh_hours())).isoformat()


def state_slots_due(receipt: datetime, now: datetime) -> list[datetime]:
    """State slots (06:17Z daily) after the receipt whose far edge has passed. By the
    clock, not by run rows: a slot GitHub never fired leaves no row but is still missed."""
    slot = receipt.replace(hour=6, minute=17, second=0, microsecond=0)
    if slot <= receipt:
        slot += timedelta(days=1)
    out = []
    while slot + timedelta(hours=STATE_SLOT_FAR_EDGE_HOURS) <= now:
        out.append(slot)
        slot += timedelta(days=1)
    return out


def state_slots_missed(receipt: datetime, now: datetime) -> int:
    return len(state_slots_due(receipt, now))


def state_slot_excused(conn, slot: datetime) -> bool:
    """Did a state run between this slot and the next write the excused class and no loud
    class (see STATE_EXCUSED_CLASS)?"""
    lo = slot.astimezone(timezone.utc).isoformat()
    hi = (slot + timedelta(days=1)).astimezone(timezone.utc).isoformat()
    loud = tuple(sorted(run_signals.LOUD))
    marks = ",".join("?" * len(loud))
    row = conn.execute(
        "SELECT COUNT(*) FROM channel_runs d WHERE d.channel = 'state' AND d.class = ? "
        "AND d.written_at >= ? AND d.written_at < ? AND NOT EXISTS ("
        "SELECT 1 FROM channel_runs l WHERE l.run_id = d.run_id AND l.channel = 'state' "
        f"AND l.class IN ({marks}))",
        (STATE_EXCUSED_CLASS, lo, hi, *loud)).fetchone()
    return bool(row[0])


def receipt_findings(conn, started_at: str, slot: str, now: datetime | None = None,
                     this_run: str = "") -> list[tuple[str, str, str]]:
    now = now or datetime.now(timezone.utc)
    out = []
    leg = conn.execute("SELECT MAX(updated_at) FROM bills").fetchone()[0]
    if leg:
        n = missed_slots(conn, normalize(leg), started_at, None, slot, this_run)
        if n > RECEIPT_MISSED_MAX["legislation"]:
            out.append(("legislation", "receipt stale",
                        f"bills.updated_at last moved {leg}; {n} scheduled runs since "
                        f"without it"))
    lit = conn.execute("SELECT MAX(status_checked_at) FROM cases").fetchone()[0]
    if lit:
        due = litigation_receipt_due(lit)
        n = missed_slots(conn, due, started_at, None, slot, this_run)
        if n > RECEIPT_MISSED_MAX["litigation"]:
            out.append(("litigation", "receipt stale",
                        f"cases.status_checked_at last moved {lit}; its refresh came due "
                        f"{due}; {n} scheduled runs since without it"))
    st = conn.execute("SELECT MAX(written_at) FROM channel_runs WHERE channel = 'state' "
                      "AND class = 'ok'").fetchone()[0]
    if st:
        due = state_slots_due(datetime.fromisoformat(normalize(st)), now)
        flags = [state_slot_excused(conn, s) for s in due]
        excused = sum(flags)
        # Misses IN A ROW: an excused slot resets the count, as the old receipt did.
        last = max((i for i, f in enumerate(flags) if f), default=-1)
        n = len(flags) - (last + 1)
        if n > RECEIPT_MISSED_MAX["state"]:
            out.append(("state", "receipt stale",
                        f"last OK reply from LegiScan {st}; {n} state slots in a row without "
                        f"one" + (f" (and {excused} excused since it: a planned deferral, "
                                  f"the ledger ceiling)" if excused else "")))
    out += tracker_findings(conn, now)
    return out


def tracker_findings(conn, now: datetime) -> list[tuple[str, str, str]]:
    """tracker_uw's receipt: red once its last good parse is TRACKER_PARSE_MAX_HOURS old."""
    lane = "channel = ? AND run_id NOT LIKE 'local%'"
    parsed = conn.execute(f"SELECT MAX(written_at) FROM channel_runs WHERE {lane} "
                          "AND class = ?", (run_signals.TRACKER, run_signals.OK)).fetchone()[0]
    first = None if parsed else conn.execute(
        f"SELECT MIN(written_at) FROM channel_runs WHERE {lane}",
        (run_signals.TRACKER,)).fetchone()[0]
    since = parsed or first
    if not since:
        return []
    age = now - datetime.fromisoformat(normalize(since))
    if age < timedelta(hours=TRACKER_PARSE_MAX_HOURS):
        return []
    hours = age.total_seconds() / 3600
    what = (f"last recorded parse of the UW tracker {parsed}" if parsed else
            f"no parse of the UW tracker recorded since its first tracker_uw row, {first}")
    return [(run_signals.TRACKER, "receipt stale",
             f"{what}, {hours:.1f}h before this Verdict; the lane reads red at "
             f"{TRACKER_PARSE_MAX_HOURS}h")]


def rotation_findings(conn, now: datetime) -> list[tuple[str, str, str]]:
    out = []
    refresh_hours = config.load_sources()["litigation"].get("status_refresh_hours", 24)
    cutoff = (now - timedelta(hours=refresh_hours + REFRESH_ROTATION_HOURS)).isoformat()
    overdue = conn.execute(
        "SELECT COUNT(*) FROM cases WHERE (status IS NULL OR status <> 'terminated') "
        "AND status_checked_at IS NOT NULL AND status_checked_at < ?", (cutoff,)).fetchone()[0]
    if overdue:
        out.append(("litigation", "rotation",
                    f"{overdue} pending row(s) not status-checked for over "
                    f"{refresh_hours + REFRESH_ROTATION_HOURS}h (refresh period "
                    f"{refresh_hours}h plus the rotation's {REFRESH_ROTATION_HOURS}h)"))
    return out


def _first_ten(items: list[str]) -> str:
    """A list in a finding: its first ten, with the full count once it holds more."""
    shown = "; ".join(items[:10])
    return shown if len(items) <= 10 else f"the first 10 of {len(items)}, {shown}"


def _scrubbed_cut(text: str | None, secrets) -> str:
    """A stored error's first 160 characters, every credential replaced before the cut."""
    return run_signals.scrub(text or "", secrets, escape=True)[:160]


def state_queue_findings(conn, started_at: str) -> list[tuple[str, str, str]]:
    """The getBill queue's two reds (ruled 2026-12-22): a row passed over past its
    rotation's bound, and a row stranded by the state run of this collect run. The rotation
    red names first each row in line ahead of the last of the bills it reds that holds a
    failed getBill, with its count and last error (ruled, Corey, 2026-12-22), the error
    scrubbed of this step's credentials before its cut, so the cut can leave no key's prefix
    for scrubbed() to miss. Quiet on a database without the table, which the first collect
    run after its push creates."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'state_deferred'").fetchone() is None:
        return []
    rows = conn.execute(
        "SELECT bill_id, state, session_id, seq, ahead, deferrals, budget_min, errors, "
        "last_error, stranded_at FROM state_deferred ORDER BY seq, bill_id").fetchall()
    past, failing, stranded, last_seq = [], [], [], None
    secrets = run_signals.env_secrets()
    for (bill_id, st, sid, seq, ahead, deferrals, budget_min, errors, last_error,
         stranded_at) in rows:
        label = st if sid is None else f"{st}/{sid}"
        if stranded_at is not None:
            if normalize(stranded_at) >= started_at:
                stranded.append(f"{bill_id} ({label})")
            continue
        if errors:
            failing.append((seq, f"{bill_id} ({label}), {errors} failure(s), the last "
                                 f"{run_signals.quote(_scrubbed_cut(last_error, secrets))}"))
        if budget_min and deferrals > 1 + ahead // budget_min:
            past.append(f"{bill_id} ({label}) deferred {deferrals} times against "
                        f"{1 + ahead // budget_min}, {ahead} ahead at a budget of {budget_min}")
            last_seq = seq
    out = []
    if past:
        ahead_of = [text for seq, text in failing if seq < last_seq]
        cause = (f", with {len(ahead_of)} row(s) holding a failed getBill ahead of the last "
                 f"of them in line: {_first_ten(ahead_of)}; the bills passed over"
                 if ahead_of else "")
        out.append(("state", "rotation",
                    f"{len(past)} queued bill(s) passed over past their rotation, deferrals "
                    f"> 1 + floor(ahead / budget_min){cause}: {_first_ten(past)}"))
    if stranded:
        out.append(("state", "stranded",
                    f"{len(stranded)} owed bill(s) stranded, no session this project polls can "
                    f"pay them, and the next state run drops them: " + ", ".join(stranded)))
    return out


def data_commit_finding(runner_temp: str | None) -> list[tuple[str, str, str]]:
    """The commit step's marker, as a finding: its own line, never folded into a generic
    failed step. Its text begins "data commit not pushed"."""
    path = os.path.join(runner_temp or ".", DATA_COMMIT_MARKER)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        text = fh.read().strip() or "data commit not pushed"
    if not text.startswith("data commit not pushed"):
        text = f"data commit not pushed: {text}"
    return [("data", "commit", text)]


# THE STEP THAT FAILED, NAMED (Corey, 2026-10-05). The steps before the Verdict, by the id
# collect.yml gives each, in run order, with the name the run shows; STEP_OUTCOMES carries
# each one's outcome as `id=outcome` pairs. A step that keeps its output leaves it at
# $RUNNER_TEMP/<id>.log; the collectors step keeps each PART's, with its exit at
# $RUNNER_TEMP/channels (see channel_crashes). Pinned to collect.yml by
# tests/test_collect_failed_step.py.
STEPS = (("checkout", "actions/checkout@v4"), ("python", "actions/setup-python@v5"),
         ("deps", "Install dependencies"), ("collectors", "Run collectors"),
         ("export", "Export JSON snapshots"), ("commit", "Commit data changes"))


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def last_line(text: str) -> str:
    """The output's last non-empty line: for a Python failure, its exception, which the
    interpreter prints after every line a `finally` block wrote."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def failed_steps(step_outcomes: str | None, runner_temp: str | None) -> list[str]:
    """Every step before the Verdict that failed, named, in collect.yml's run order (Corey,
    2026-12-20): the collectors step with the parts that exited non-zero, whose lines are
    their own findings; another step with its last line where it kept its output. The job
    line named the first failed step alone, so 50448413925 (12-19) read red on `tracker_uw`
    and nothing named its export, which died on a Turso drop and cost the slot its data
    commit. A skipped or cancelled step is no failure. Empty when STEP_OUTCOMES names none."""
    outcomes = dict(pair.split("=", 1) for pair in (step_outcomes or "").split() if "=" in pair)
    tmp = runner_temp or "."
    out = []
    for sid, name in STEPS:
        if outcomes.get(sid) != "failure":
            continue
        crashed = [c for c, _, _ in channel_crashes(runner_temp)] if sid == "collectors" else []
        if crashed:
            out.append(f"`{name}` failed: {', '.join(crashed)} exited non-zero")
            continue
        line = last_line(_read(os.path.join(tmp, f"{sid}.log")))
        out.append(f"`{name}` failed: {line}" if line
                   else f"`{name}` failed; its output is in the run's log")
    return out


def job_findings(job_status: str, step_outcomes: str | None = None,
                 runner_temp: str | None = None) -> list[tuple[str, str, str]]:
    """The job's own findings when it is not green: one line for each step that failed, in
    run order, or the status alone when no outcome names a failed step."""
    if not job_status or job_status == "success":
        return []
    return ([("job", "job", line) for line in failed_steps(step_outcomes, runner_temp)]
            or [("job", "job", f"an earlier step ended `{job_status}`")])


def verdict(conn, rid: str, slot: str, started_at: str, job_status: str,
            now: datetime | None = None,
            runner_temp: str | None = None,
            step_outcomes: str | None = None) -> list[tuple[str, str, str]]:
    """Every finding, as (channel, class, evidence). The run is red when this is non-empty."""
    now = now or datetime.now(timezone.utc)
    findings: list[tuple[str, str, str]] = job_findings(job_status, step_outcomes, runner_temp)
    findings += data_commit_finding(runner_temp)
    rows = this_run_rows(conn, rid)
    seen = {r[0] for r in rows}
    # A channel that crashed is named by its own `failed` row when it could write one, and
    # otherwise by the step's record of its exit and its log's last line -- never also as
    # "unrecorded", which says less.
    failed_rows = {r[0] for r in rows if r[1] == run_signals.FAILED}
    crashed = set()
    for ch, code, line in channel_crashes(runner_temp):
        crashed.add(ch)
        if ch not in failed_rows:
            findings.append((ch, run_signals.FAILED,
                             f"exited {code}: {line}" if line else f"exited {code}"))
    for ch in expected_channels(slot):
        if ch not in seen and ch not in crashed:
            findings.append((ch, "unrecorded", "no channel_runs row this run: the collector "
                                               "did not reach its end (see the steps above)"))
    for ch, cls, ev in rows:
        if cls in run_signals.LOUD:
            findings.append((ch, cls, ev))
    # The heartbeat keys `runs` on GitHub's run id without the attempt.
    findings += receipt_findings(conn, started_at, slot, now, this_run=rid.split(".", 1)[0])
    findings += rotation_findings(conn, now)
    findings += state_queue_findings(conn, started_at)
    order = {c: i for i, c in enumerate(FINDING_ORDER)}
    return sorted(findings, key=lambda f: (order.get(f[1], 99), f[0]))


def scrubbed(findings) -> list[tuple[str, str, str]]:
    """Every evidence line scrubbed again, here, of every credential in this step's
    environment and every URL's query string (ruling 2a). Actions masks secrets in the
    run log, not in text a step sends to the Issues API, so the comment cannot lean on the
    mask. The rows were scrubbed when the collectors wrote them; this holds for a row any
    other writer left, and for the verdict's own findings."""
    secrets = run_signals.env_secrets()
    return [(ch, cls, run_signals.scrub(
        ev or "", secrets, limit=QUEUE_EVIDENCE_MAX if (ch, cls) == ("state", "rotation")
        else run_signals.EVIDENCE_MAX)) for ch, cls, ev in findings]


def body(findings, rid: str, slot: str, run_url: str) -> str:
    # The mention first, as the audit and dom-checks lanes open theirs: it notifies
    # whatever the watch status, where a bot comment alone reaches only watchers.
    lines = ["cc @CSU-J3", "",
             f"**collect red** -- run [{rid}]({run_url}), slot `{slot or 'dispatch'}`", "",
             "| channel | class | evidence |", "|---|---|---|"]
    for ch, cls, ev in scrubbed(findings):
        ev = ev.replace("|", "\\|")
        lines.append(f"| {ch} | {cls} | {ev} |")
    lines += ["", "A person closes this issue against the first clean run (unit 99, R8)."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    config.load_env()
    rid = run_signals.run_id()
    slot = os.environ.get("SLOT") or "dispatch"
    started_at = normalize(os.environ.get("RUN_STARTED_AT")
                           or datetime.now(timezone.utc).isoformat())
    job_status = os.environ.get("JOB_STATUS") or "unknown"
    step_outcomes = os.environ.get("STEP_OUTCOMES")
    run_url = os.environ.get("RUN_URL") or ""
    runner_temp = os.environ.get("RUNNER_TEMP")
    out = os.path.join(runner_temp or ".", "collect-verdict.md")
    try:
        conn = db.connect()
    except Exception as exc:
        findings = (job_findings(job_status, step_outcomes, runner_temp)
                    + [("job", "job", f"the verdict could not open the database: "
                                      f"{type(exc).__name__}")] + data_commit_finding(runner_temp))
    else:
        try:
            findings = verdict(conn, rid, slot, started_at, job_status,
                               runner_temp=runner_temp, step_outcomes=step_outcomes)
        except Exception as exc:
            # The type only, in the body: it goes to an issue, which GitHub does not mask,
            # and a libsql error can name the database URL, itself a secret here. The
            # message goes to the log, scrubbed of every credential in the environment.
            findings = (job_findings(job_status, step_outcomes, runner_temp)
                        + [("job", "job", f"the verdict could not read the database: "
                                          f"{type(exc).__name__}")] + data_commit_finding(runner_temp))
            print(f"collect verdict: database read failed -- "
                  f"{run_signals.scrub(str(exc), run_signals.env_secrets())}",
                  file=sys.stderr)
        finally:
            conn.close()
    if not findings:
        print(f"collect verdict: clean ({', '.join(expected_channels(slot))} recorded, "
              f"receipts fresh)")
        return 0
    text = body(findings, rid, slot, run_url)
    with open(out, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    print("collect verdict: RED")
    for ch, cls, ev in scrubbed(findings):
        print(f"  {ch}: {cls}: {ev}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
