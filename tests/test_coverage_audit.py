"""Suite for tools/coverage_audit.py.

Offline and deterministic: temp SQLite DB, no network, never touches Turso. `main()` runs
only with config.load_env and db.connect replaced (the section 1 and section 8 tests),
since the real ones route to production Turso when the env is set. The rest drive the
pure helpers plus a conn-parameterized section-2 scan, so the suite can never read the
remote.

Two things here are regression pins rather than ordinary coverage, and they are the
reason this file exists:

  * The DATE STRIP. `held on 10-28-2025` yields the docket-shaped token `28-2025`, and
    both of the parse artifacts this filter removes were reported as coverage gaps
    before it existed. Remove the strip and section 2 grows false entries that read
    exactly like real ones.
  * The UNION seed set. Against the tracker artifact alone the alarm reads 2 rather
    than 0, the two extras being config seeds that are polled every run (handoff 26
    section 3, shipped as a bug once). `test_alarm_artifact_alone_would_false_fire`
    pins that difference so nobody "simplifies" seeded_keys back to one source.

Run:  pytest tests/test_coverage_audit.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import pytest  # noqa: E402

from tools import coverage_audit as ca  # noqa: E402


class Row(dict):
    """cases rows are sqlite3.Row-like; dict access is all the helpers use."""


def _row(case_id, docket, court, status="terminated", superseded_by=None, caption="X v. Y"):
    return Row(case_id=case_id, docket_number=docket, court=court, status=status,
               superseded_by=superseded_by, caption=caption)


# --- the acknowledged-blocked register --------------------------------------
#
# EVERY MUTATION BELOW RUNS FROM AN ASSERTED-GREEN BASELINE, which is the point of the
# first test and the reason the rest mean anything. A suppression test that never
# establishes the suppressed state is asserting against nothing: it would pass equally
# if the register did not work at all. So the baseline asserts 0 unacknowledged FIRST,
# and each mutation then asserts that one changed thing puts the row back.

from datetime import date, timedelta  # noqa: E402

ACK_DAY = date(2026, 9, 18)
TODAY = date(2026, 9, 20)          # after acknowledged_on, before review_by


def _ack(**over):
    base = dict(case_id="72335259", docket_number="2:26-cv-00156",
                court="Southern District of West Virginia",
                blocked_because="verify() refuses a non-terminated source",
                unblocked_when="source_terminated",
                acknowledged_on=ACK_DAY, review_by=date(2026, 11, 17))
    return {**base, **over}


def _blocked_row(**over):
    # `pending` is the blocked state: the source has NOT terminated, so the pair cannot
    # be asserted and the acknowledgement holds.
    kw = {"status": "pending"}
    kw.update(over)
    return _row("72335259", "2:26-cv-00156", "Southern District of West Virginia", **kw)


def test_baseline_an_acknowledged_row_leaves_the_count_and_still_prints():
    """THE GREEN BASELINE every mutation below is measured against."""
    alarm = [_blocked_row()]
    counted, blocked, lapsed = ca.partition_alarm(alarm, [_ack()], TODAY, {})
    assert (len(counted), len(blocked), len(lapsed)) == (0, 1, 0)
    # It is out of the COUNT and out of nothing else -- the row is still in hand, with
    # its entry, for section 1 to print. An acknowledgement, not a suppression.
    assert blocked[0][0]["case_id"] == "72335259"
    assert blocked[0][1]["unblocked_when"] == "source_terminated"


def test_mutation_one_a_fired_condition_does_not_suppress():
    """The designed happy path: the source terminates, the pair becomes assertable, and
    the alarm must go back to demanding the work."""
    alarm = [_blocked_row(status="terminated")]
    counted, blocked, lapsed = ca.partition_alarm(alarm, [_ack()], TODAY, {})
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert "condition fired" in lapsed[0][2]
    # And a lapsed row is in the count main() prints and exits on, which is the whole
    # claim (Corey's ruling, 2026-12-11). This line asserted the lapsed list alone
    # until then, and the count never held the row.
    assert counted[0] is lapsed[0][0]


def test_mutation_two_an_expired_entry_does_not_suppress():
    """review_by passes with the condition unfired. A blocked row that outlives its
    reason RESURFACES rather than being filed away."""
    alarm = [_blocked_row()]
    expired = _ack(review_by=TODAY - timedelta(days=1))
    counted, blocked, lapsed = ca.partition_alarm(alarm, [expired], TODAY, {})
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert "expired" in lapsed[0][2]
    # The boundary: review_by == today is NOT past due, matching assert-gates' `<`.
    assert ca.partition_alarm(alarm, [_ack(review_by=TODAY)], TODAY, {})[1]


def test_mutation_three_a_corroborator_mismatch_does_not_suppress():
    """THE P0 MUTATION, and the one the review layer's premise would have missed.

    `court`/`docket_number` freeze when a row is un-seeded, so they survive the rewrite
    that fires section 1. What they do not survive is a RE-SEED under a different
    spelling. An entry keyed on the old pair would then stop applying silently, because
    a re-seeded row does not fire anyway -- and if the row is later dropped again the
    alarm returns with no explanation. Matching on case_id and CHECKING the pair makes
    that lapse loud instead.
    """
    moved = _row("72335259", "2:26-cv-156", "Southern District of West Virginia",
                 status="pending")
    counted, blocked, lapsed = ca.partition_alarm([moved], [_ack()], TODAY, {})
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert "the row moved" in lapsed[0][2]
    # Court alone is enough; the pair is checked together, like the seed join itself.
    court_moved = _blocked_row()
    court_moved["court"] = "District of West Virginia"
    assert ca.partition_alarm([court_moved], [_ack()], TODAY, {})[0]
    assert ca.partition_alarm([court_moved], [_ack()], TODAY, {})[2]


def test_the_corroborator_check_runs_before_the_condition():
    """Order matters: a moved row whose status also flipped reports that it MOVED, not
    that the condition fired, because the entry may no longer be about this row at all
    and 'condition fired' would assert something about a pair nobody has checked."""
    both = _row("72335259", "2:26-cv-99999", "Southern District of West Virginia",
                status="terminated")
    why = ca.ack_lapse(both, _ack(), TODAY, {})
    assert "the row moved" in why


def test_an_unacknowledged_row_is_untouched_by_the_register():
    """The register must not reach rows it does not name -- the failure that would make
    it a blanket silencer rather than a per-row ruling."""
    other = _row("99999999", "1:26-cv-00001", "District of Nowhere", status="pending")
    counted, blocked, lapsed = ca.partition_alarm([other], [_ack()], TODAY, {})
    assert [r["case_id"] for r in counted] == ["99999999"]
    assert (blocked, lapsed) == ([], [])


def test_an_entry_whose_row_stopped_firing_is_reported_not_counted():
    """An entry that outlives its row is the same rot the expiry exists for."""
    assert [a["case_id"] for a in ca.dangling_acks([], [_ack()])] == ["72335259"]
    assert ca.dangling_acks([_blocked_row()], [_ack()]) == []


# --- successor_held: a pair waiting on CourtListener holding its successor --
#
# Utah's 72334921, ruled 2026-12-24 (Corey): the district row's pair to the Tenth
# Circuit's 26-4170 has no correct action until CourtListener holds that docket. The
# entry holds while `cases` has no bound row on the court and docket it names, lapses on
# the bind, and lapses on review_by with the docket still missing. CourtListener created
# 26-4170 the same day and collect 51680973955 bound it as 75571547, so Utah's entry
# never landed and the condition stays with no entry using it (Corey, 2026-12-25). Every
# row here is one the test writes.

UTAH_DAY = date(2026, 12, 24)


def _successor_ack(**over):
    base = dict(case_id="72334921", docket_number="2:26-cv-00166",
                court="District of Utah",
                blocked_because="CourtListener holds no docket for 26-4170",
                unblocked_when="successor_held",
                successor_court="ca10", successor_docket="26-4170",
                acknowledged_on=UTAH_DAY, review_by=date(2027, 1, 24))
    return {**base, **over}


def _district_row():
    return _row("72334921", "2:26-cv-00166", "District of Utah", status="terminated")


def test_successor_held_holds_while_cases_has_no_row_on_the_successor():
    """The baseline the next three are measured against: nothing on ca10 26-4170, so
    the entry holds and the row is out of the count."""
    alarm = [_district_row()]
    rows = alarm + [
        # The docket at another court, and another docket at the court: neither is it.
        _row("1", "26-4170", "Ninth Circuit", status="pending"),
        _row("2", "26-4171", "Tenth Circuit", status="pending"),
    ]
    counted, blocked, lapsed = ca.partition_alarm(alarm, [_successor_ack()], UTAH_DAY,
                                                  ca.held_dockets(rows))
    assert (len(counted), len(blocked), len(lapsed)) == (0, 1, 0)
    # The district row reads terminated, source_terminated's trigger and not this one's.
    assert blocked[0][1]["unblocked_when"] == "successor_held"


def test_successor_held_fires_once_cases_holds_the_successor():
    """The bind writes the successor's row with the seed's court name. The entry lapses
    and the row is back in the count, naming the case_id the pair links to."""
    alarm = [_district_row()]
    rows = alarm + [_row("75000001", " 26-4170 ", "Tenth Circuit ", status="pending")]
    held = ca.held_dockets(rows)
    assert held[("ca10", "26-4170")] == "75000001"
    counted, blocked, lapsed = ca.partition_alarm(alarm, [_successor_ack()], UTAH_DAY, held)
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert counted[0] is lapsed[0][0]
    assert lapsed[0][2] == "condition fired -- successor_held, ca10 26-4170 held as 75000001"


def test_successor_held_lapses_by_date_with_the_successor_still_missing():
    """review_by passes with nothing on ca10 26-4170, and the row comes back."""
    alarm = [_district_row()]
    counted, blocked, lapsed = ca.partition_alarm(alarm, [_successor_ack()],
                                                  date(2027, 1, 25), {})
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert lapsed[0][2] == "expired -- review_by 2027-01-24"
    # review_by itself is not past due.
    assert ca.partition_alarm(alarm, [_successor_ack()], date(2027, 1, 24), {})[1]
    # Bound and past due at once, the lapse reports the bind, the event that makes the
    # pair doable.
    held = ca.held_dockets([_row("75000001", "26-4170", "Tenth Circuit", status="pending")])
    why = ca.ack_lapse(_district_row(), _successor_ack(), date(2027, 1, 25), held)
    assert why.startswith("condition fired -- successor_held")


def test_held_dockets_keys_on_the_court_id_and_skips_an_unclassified_court():
    rows = [_row("1", "26-4170", "Tenth Circuit"), _row("2", "1:25-cv-03501", "D.D.C."),
            _row("3", None, "Tenth Circuit"), _row("4", "26-1", None)]
    assert ca.held_dockets(rows) == {("ca10", "26-4170"): "1"}
    # Two bound rows on one key name the first, as main()'s SELECT orders them.
    assert ca.held_dockets([_row("1", "26-4170", "Tenth Circuit"),
                            _row("9", "26-4170", "Tenth Circuit")]) == {("ca10", "26-4170"): "1"}


def test_a_slug_row_on_the_successor_is_no_bind():
    """collect_case's B2-only branch writes a slug row with the seed's court and docket
    for a seed with no court_id, and asks CourtListener nothing. The block is
    CourtListener holding no docket, so the entry holds through it."""
    alarm = [_district_row()]
    slug = _row("united-states-v-utah", "26-4170", "Tenth Circuit", status=None)
    held = ca.held_dockets(alarm + [slug])
    assert ("ca10", "26-4170") not in held
    assert ca.partition_alarm(alarm, [_successor_ack()], UTAH_DAY, held)[1]


# --- the loader refuses rather than falling through -------------------------

def _write(tmp_path, body):
    p = tmp_path / "acks.yaml"
    p.write_text(body, encoding="utf-8")
    return p


BASE_ENTRY = """- case_id: "72335259"
  docket_number: "2:26-cv-00156"
  court: "Southern District of West Virginia"
  blocked_because: "x"
  unblocked_when: source_terminated
  acknowledged_on: 2026-09-18
  review_by: 2026-11-17
"""


def test_the_live_register_exists_and_loads():
    """The live register's shape, never its rows: the file is there, and load_acks reads
    it, which validates every entry. load_acks returns [] for a missing file, so the
    existence check is the half that catches a deleted register. What it holds is a
    ruling's to change, and no test pins it (Corey, 2026-12-15)."""
    assert os.path.isfile(ca.ACKS_PATH)
    assert isinstance(ca.load_acks(), list)


def test_an_unrecognised_unblocked_when_is_refused_not_treated_as_never_firing(tmp_path):
    """THE assert-gates.mjs:93 HAZARD, DESIGNED OUT. That script's header records that a
    misspelled `recheck_after` would let an expired claim pass. The same slip here would
    be worse: a value outside the vocabulary would make an entry that can NEVER lapse --
    a permanent silencer created by a typo. It is a hard refusal instead."""
    p = _write(tmp_path, BASE_ENTRY.replace("source_terminated", "source_termianted"))
    with pytest.raises(ValueError, match="closed vocabulary"):
        ca.load_acks(p)


def test_an_unknown_field_is_refused(tmp_path):
    p = _write(tmp_path, BASE_ENTRY + "  recheck_after: 2026-11-17\n")
    with pytest.raises(ValueError, match="unknown field"):
        ca.load_acks(p)


def test_a_missing_required_field_is_refused(tmp_path):
    p = _write(tmp_path, BASE_ENTRY.replace('  review_by: 2026-11-17\n', ""))
    with pytest.raises(ValueError, match="missing required field"):
        ca.load_acks(p)


def test_a_quoted_date_is_refused(tmp_path):
    """A string that looks like a date would compare against `today` as a string and
    the expiry would silently stop working."""
    p = _write(tmp_path, BASE_ENTRY.replace("review_by: 2026-11-17",
                                            'review_by: "2026-11-17"'))
    with pytest.raises(ValueError, match="must be a YAML date"):
        ca.load_acks(p)


def test_a_missing_register_is_empty_rather_than_an_error(tmp_path):
    """No register is the ordinary state for a repo that has acknowledged nothing."""
    assert ca.load_acks(tmp_path / "nope.yaml") == []


SUCCESSOR_ENTRY = BASE_ENTRY.replace("  unblocked_when: source_terminated\n",
                                     "  unblocked_when: successor_held\n"
                                     "  successor_court: ca10\n"
                                     '  successor_docket: "26-4170"\n')


def test_a_successor_held_entry_loads_with_both_fields(tmp_path):
    [e] = ca.load_acks(_write(tmp_path, SUCCESSOR_ENTRY))
    assert (e["unblocked_when"], e["successor_court"], e["successor_docket"]) == (
        "successor_held", "ca10", "26-4170")


def test_a_padded_successor_docket_loads_stripped_and_meets_the_bind(tmp_path):
    """The loader strips the docket, so a loaded entry fires on the row the bind wrote."""
    padded = SUCCESSOR_ENTRY.replace('successor_docket: "26-4170"',
                                     'successor_docket: " 26-4170 "')
    [e] = ca.load_acks(_write(tmp_path, padded))
    assert e["successor_docket"] == "26-4170"
    source = _row("72335259", "2:26-cv-00156", "Southern District of West Virginia")
    bound = _row("75000001", "26-4170", "Tenth Circuit", status="pending")
    counted, blocked, lapsed = ca.partition_alarm(
        [source], [e], date(2026, 9, 20), ca.held_dockets([source, bound]))
    assert (len(counted), len(blocked), len(lapsed)) == (1, 0, 1)
    assert lapsed[0][2].startswith("condition fired -- successor_held")


@pytest.mark.parametrize("drop", ["  successor_court: ca10\n",
                                  '  successor_docket: "26-4170"\n'])
def test_successor_held_is_refused_without_its_fields(tmp_path, drop):
    """An entry the condition can't evaluate is refused, the same as an unrecognised
    unblocked_when, since it would read like one that lapses on the bind."""
    p = _write(tmp_path, SUCCESSOR_ENTRY.replace(drop, ""))
    with pytest.raises(ValueError, match="unblocked_when successor_held requires successor_"):
        ca.load_acks(p)


@pytest.mark.parametrize("field", ["  successor_court: ca10\n",
                                   '  successor_docket: "26-4170"\n'])
def test_the_successor_fields_are_refused_beside_another_condition(tmp_path, field):
    p = _write(tmp_path, BASE_ENTRY + field)
    with pytest.raises(ValueError, match=r"is read by \['successor_held'\] alone"):
        ca.load_acks(p)


@pytest.mark.parametrize("old, new, match", [
    ("successor_court: ca10", "successor_court: ca01", "no CourtListener court id"),
    ("successor_court: ca10", "successor_court: Tenth Circuit", "no CourtListener court id"),
    ('successor_docket: "26-4170"', "successor_docket: 264170", "non-empty string"),
    ('successor_docket: "26-4170"', 'successor_docket: " "', "non-empty string"),
])
def test_a_successor_no_row_can_match_is_refused(tmp_path, old, new, match):
    """A court id COURT_IDS never yields, or a docket no row's string can equal, would
    leave the entry to review_by alone."""
    p = _write(tmp_path, SUCCESSOR_ENTRY.replace(old, new))
    with pytest.raises(ValueError, match=match):
        ca.load_acks(p)


# --- section 1, the reconciliation alarm ------------------------------------

def test_alarm_silent_when_every_unseeded_row_is_linked():
    rows = [_row("1", "1:25-cv-00371", "District of New Hampshire", superseded_by="9"),
            _row("2", "5:25-cv-00548", "Middle District of Georgia")]
    seeded = {("5:25-cv-00548", "Middle District of Georgia")}
    assert ca.unreconciled(rows, seeded) == []


def test_alarm_fires_on_the_ky_va_nm_state():
    """Unseeded and unlinked: the exact state KY/VA/NM sat in for weeks."""
    rows = [_row("72334676", "3:26-cv-00019", "Eastern District of Kentucky")]
    assert [r["case_id"] for r in ca.unreconciled(rows, set())] == ["72334676"]


def test_alarm_join_is_docket_and_court_together():
    """Same docket number at a different court is a different case."""
    rows = [_row("1", "1:25-cv-00371", "District of New Hampshire")]
    assert ca.unreconciled(rows, {("1:25-cv-00371", "District of Maryland")})


def test_alarm_artifact_alone_would_false_fire():
    """The handoff-26 trap, pinned. A config seed is polled every run; drop it from
    the seed set and the alarm reports it as covered by nothing."""
    config_seed = _row("71499795", "1:25-cv-03501", "D.D.C.", status="terminated")
    tracker_only = {("5:25-cv-00548", "Middle District of Georgia")}
    union = tracker_only | {("1:25-cv-03501", "D.D.C.")}
    assert ca.unreconciled([config_seed], tracker_only)   # artifact alone: false fire
    assert ca.unreconciled([config_seed], union) == []    # union: silent, correct


# --- section 2, unresolvable references -------------------------------------

def _scan(conn, held):
    return ca.unresolvable_refs(conn, held)


@pytest.fixture()
def conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "t.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE case_entries (case_id TEXT, description TEXT)")
    yield c
    c.close()


def test_dates_are_stripped_before_matching(conn):
    """`held on 10-28-2025` must not become the docket reference `28-2025`."""
    conn.execute("INSERT INTO case_entries VALUES (?, ?)",
                 ("71499795", "TRANSCRIPT held on 10-28-2025; Issuance: 10-30-2025."))
    assert _scan(conn, set()) == {}


def test_real_unresolvable_reference_is_reported(conn):
    conn.execute("INSERT INTO case_entries VALUES (?, ?)",
                 ("71499795", "USCA Case Number 26-5243 for 113 Notice of Appeal"))
    refs = _scan(conn, set())
    assert list(refs) == ["26-5243"]
    assert refs["26-5243"][0][0] == "71499795"


def test_district_original_behind_a_held_circuit_row_is_reported(conn):
    """The four-gap shape: a circuit row naming a district docket nobody holds."""
    conn.execute("INSERT INTO case_entries VALUES (?, ?)",
                 ("72356732", "CASE OPENED. notice of appeal filed in 2:25-cv-09149-DOC-ADS"))
    assert list(_scan(conn, set())) == ["2:25-cv-09149"]


def test_held_dockets_are_not_reported(conn):
    conn.execute("INSERT INTO case_entries VALUES (?, ?)",
                 ("1", "Originating case number: 3:26-cv-00042-RCY"))
    assert _scan(conn, {"3:26-cv-00042"}) == {}


def test_entry_number_brackets_never_match(conn):
    """[6] and [32] are docket entry references; the year-dash form excludes them."""
    conn.execute("INSERT INTO case_entries VALUES (?, ?)",
                 ("72347022", "re [6] Motion, [32] Response, [106] Order [Entered: 02/2"))
    assert _scan(conn, set()) == {}


# --- section 3, the cert watch list -----------------------------------------

def test_cert_watch_holds_terminated_circuit_rows_only():
    rows = [_row("72347022", "26-1225", "Sixth Circuit"),
            _row("73674243", "26-5657", "Sixth Circuit", status="pending"),
            _row("71453026", "2:25-cv-01481", "Western District of Pennsylvania")]
    assert [r["case_id"] for r in ca.cert_watch(rows)] == ["72347022"]


def test_cert_watch_excludes_a_linked_circuit_row():
    rows = [_row("72347022", "26-1225", "Sixth Circuit", superseded_by="99")]
    assert ca.cert_watch(rows) == []


# --- section 4, the derived-column alarm ------------------------------------
# Shown to FIRE before its zero is trusted. A zero-expected check proves nothing until
# the pattern is demonstrated to match something -- the standing invariant this repo
# wrote after a grep returned 0 because it was wrong, not because the log was clean.


@pytest.fixture()
def drift_conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "d.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE cases (case_id TEXT, court TEXT, docket_number TEXT,"
              " latest_entry_at TEXT)")
    c.execute("CREATE TABLE case_entries (id INTEGER PRIMARY KEY, case_id TEXT, entry_at TEXT)")
    # Section 4 derives from record_entries since the R1 switch; on rows no entry claims
    # it is exactly the rows, which is all this fixture holds. The real view, with
    # entries, is exercised below (test_derived_drift_follows_the_entry_not_the_stale_row).
    c.execute("CREATE VIEW record_entries AS SELECT case_id, entry_at FROM case_entries")
    yield c
    c.close()


def _case(conn, case_id, stored, entries):
    conn.execute("INSERT INTO cases VALUES (?,?,?,?)", (case_id, "D. Test", "1:25-cv-1", stored))
    for e in entries:
        conn.execute("INSERT INTO case_entries (case_id, entry_at) VALUES (?,?)", (case_id, e))


def test_derived_drift_silent_when_the_column_equals_its_derivation(drift_conn):
    _case(drift_conn, "A", "2026-08-06", ["2026-05-15", "2026-08-06"])
    assert ca.derived_drift(drift_conn) == []


def test_derived_drift_fires_on_the_west_virginia_shape(drift_conn):
    """The exact defect: the column behind an entry the table already holds. This is
    the assertion that makes the 0 in production meaningful."""
    _case(drift_conn, "72335259", "2026-05-15", ["2026-05-15", "2026-07-13", "2026-08-06"])
    fired = ca.derived_drift(drift_conn)
    assert len(fired) == 1
    assert fired[0]["case_id"] == "72335259"
    assert fired[0]["stored"] == "2026-05-15"
    assert fired[0]["derived"] == "2026-08-06"


def test_derived_drift_fires_when_a_case_has_no_entries_but_a_stored_value(drift_conn):
    """The LEFT JOIN arm. An INNER JOIN would drop this row and the alarm would read
    clean on a case whose column is invented -- a different defect, silently hidden."""
    _case(drift_conn, "B", "2026-08-06", [])
    fired = ca.derived_drift(drift_conn)
    assert len(fired) == 1 and fired[0]["derived"] is None


def test_derived_drift_silent_on_a_case_with_neither(drift_conn):
    """No entries and no stored value agree at NULL, and must not fire."""
    _case(drift_conn, "C", None, [])
    assert ca.derived_drift(drift_conn) == []


# --------------------------------------------------------------------------- #
# Section 2 classifies the KIND of gap (handoff 85)
#
# The list used to be undifferentiated and was read as one candidate, which cost a
# handoff. The distinction was already written down -- in the module docstring --
# and a docstring is not what a reader of the OUTPUT sees. Information in the wrong
# place is not available.
# --------------------------------------------------------------------------- #
def test_a_district_token_named_by_a_circuit_row_is_a_predecessor():
    """We hold the appeal and not the case under it: seed, then supersede FORWARD.
    This is the CA/OR/AZ shape, three real gaps closed in handoff 85."""
    assert ca.classify_ref("2:25-cv-09149", ["Ninth Circuit"], ["26-1232"]) == "predecessor"


def test_a_circuit_token_named_by_a_district_row_is_a_successor():
    """We hold the original and not what continued it: the CT/NY and 26-5243 shape."""
    assert ca.classify_ref("26-5243", ["D.D.C."], ["1:25-cv-03501"]) == "successor"


def test_the_naming_rows_own_docket_in_another_notation_is_noise():
    """Arizona's local format renders the HELD 2:26-cv-00066 as the token 26-00066.
    Surfaced by seeding that very docket, so it is a live shape and not a
    hypothetical -- and it is noise rather than a gap."""
    assert ca.classify_ref("26-00066", ["District of Arizona"], ["2:26-cv-00066"]) == "self-ref"


def test_self_reference_wins_over_the_shape_test():
    """Checked FIRST on purpose: a self-reference can otherwise look like a
    successor (circuit-form token, district naming row) and send a reader hunting
    for a docket the project already holds."""
    assert ca.classify_ref("26-00066", ["District of Arizona"], ["2:26-cv-00066"]) != "successor"


def test_an_ordinary_cross_reference_is_neither():
    """Most of what remains is a filing naming some OTHER case -- a related case, a
    miscellaneous docket. Not a coverage gap of either actionable shape, and it must
    not be labelled as one."""
    assert ca.classify_ref("8:25-cv-01370", ["Central District of California"],
                           ["2:25-cv-09149"]) == "reference"


# --- section 5, the vocabulary alarm ----------------------------------------
#
# Synthetic rows only. The suite never reads data/doj_cases.json: the cron rewrites
# that file, so a test pinned to it would go red for reasons that are not the test's
# subject, and would report a UW edit as a defect in this code. The live reading --
# 32 rows, 0 unclassified, 0 null court_id on 2026-09-07 -- is a dated measurement and
# lives in docs/status.md, not here.
#
# Every expect-0 alarm in this file is red-proved before it is trusted. An alarm that
# has never been seen fire is an assumption; this suite's own history is the argument
# (see the zero-expected-grep invariant in docs/status.md).


def _seed(court, court_id, state="Somewhere", docket="1:26-cv-00001"):
    return {"state": state, "court": court, "court_id": court_id,
            "docket_number": docket, "caption": "United States v. X"}


def test_vocab_alarm_fires_on_an_unmapped_court_name():
    # The exact defect that hid for seventeen days: UW types a court name that is not
    # a key, COURT_IDS.get returns None, court_id is null, the row never resolves.
    rows = [_seed("Ninth District", None, state="Somewhere", docket="2:26-cv-00002")]
    out = ca.unclassified_courts(rows)
    assert len(out) == 1
    assert out[0]["court"] == "Ninth District"


def test_vocab_alarm_fires_on_a_null_court_id_even_when_the_name_classifies():
    # The second predicate, and it is not the first one twice. The artifact is a
    # committed file that can outlive an edit to the map, so a real name can arrive
    # beside a null id. Checking only the name would miss it.
    assert ca.unclassified_courts([_seed("Ninth Circuit", None)]) != []


def test_vocab_alarm_fires_on_a_stale_id_whose_name_no_longer_classifies():
    # The mirror case: a non-null id beside a name that is not a key -- what removing
    # an alias would leave behind. Checking only the id would miss THIS one, which is
    # why both predicates are evaluated rather than one standing in for the other.
    assert ca.unclassified_courts([_seed("Eighth Districts", "ca8")]) != []


def test_vocab_alarm_is_silent_on_the_two_aliases():
    # 6470a79's aliases are inside COURT_IDS, so UW's spellings classify. If this ever
    # fires, the aliases were dropped and the two rows they cover stop resolving.
    rows = [_seed("Eighth District", "ca8"), _seed("DC Circuit", "cadc")]
    assert ca.unclassified_courts(rows) == []


def test_vocab_alarm_is_silent_on_ordinary_names():
    rows = [_seed("Ninth Circuit", "ca9"), _seed("District of Minnesota", "mnd"),
            _seed("D.C. Circuit", "cadc")]
    assert ca.unclassified_courts(rows) == []


def test_vocab_alarm_is_silent_on_an_empty_artifact():
    # load_tracker_seeds returns [] when the artifact is missing, which is not an
    # error -- the config seeds still run. An empty list must not read as an alarm.
    assert ca.unclassified_courts([]) == []


def test_vocab_alarm_does_not_police_config_seed_spellings():
    # THE SCOPE CORRECTION, pinned. 'D.D.C.' is how config/sources.yaml spells the
    # district court, with a hand-authored court_id; it is not a COURT_IDS key and
    # never needs to be, because collect_case reads court_id straight off the seed.
    # This section takes ARTIFACT rows, so a config spelling can only reach it by
    # someone widening the caller to pass `cases` rows or config seeds -- which is the
    # scope error C0 caught before it shipped, and would have made this alarm born red
    # on two healthy rows.
    assert ca.unclassified_courts([_seed("D.D.C.", "dcd")]) != []


# --- section 6, the bootstrap alarm -----------------------------------------


@pytest.fixture()
def cases_conn(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "cases.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE cases (case_id TEXT PRIMARY KEY, docket_number TEXT, "
              "court TEXT, status TEXT, entries_synced_at TEXT, superseded_by TEXT)")
    return c


def _boot_case(conn, case_id, synced, superseded, status="terminated"):
    conn.execute("INSERT INTO cases VALUES (?, ?, ?, ?, ?, ?)",
                 (case_id, "1:26-cv-00001", "District of Somewhere", status,
                  synced, superseded))


def test_bootstrap_alarm_fires_on_a_never_polled_unlinked_row(cases_conn):
    _boot_case(cases_conn, "1", synced=None, superseded=None)
    out = ca.unbootstrapped(cases_conn)
    assert [r["case_id"] for r in out] == ["1"]


def test_bootstrap_alarm_is_silent_on_the_pa_nh_md_shape(cases_conn):
    # A terminated district docket continued as a circuit appeal is COMPLETE, not
    # unbootstrapped. Three real rows have held a NULL mark since handoff 13 and
    # always will; without the superseded_by clause this query reads 3 instead of 0,
    # and a check that needs a caveat every time is a check that stops being run.
    _boot_case(cases_conn, "1", synced=None, superseded="99")
    assert ca.unbootstrapped(cases_conn) == []


def test_bootstrap_alarm_is_silent_on_a_polled_row(cases_conn):
    _boot_case(cases_conn, "1", synced="2026-09-01T00:00:00", superseded=None,
          status="pending")
    assert ca.unbootstrapped(cases_conn) == []


def test_bootstrap_alarm_separates_the_two_clauses(cases_conn):
    # All four combinations at once, so a rewrite that drops either clause fails here
    # rather than in production: only the both-NULL row may fire.
    _boot_case(cases_conn, "fires", synced=None, superseded=None)
    _boot_case(cases_conn, "linked", synced=None, superseded="99")
    _boot_case(cases_conn, "polled", synced="2026-09-01T00:00:00", superseded=None)
    _boot_case(cases_conn, "both", synced="2026-09-01T00:00:00", superseded="99")
    assert [r["case_id"] for r in ca.unbootstrapped(cases_conn)] == ["fires"]


# --- section 7, the state-bill status vocabulary -----------------------------
#
# Section 5's pattern: synthetic rows, never the live table. The tripwire for the one
# off-ramp case still unreachable on live data (ruled 2026-09-26): a NON-NULL status
# the page has no word for. NULL is keyed on /state-bills and must stay silent here.


def _sb(state_bill_id, status, state="PA", bill_number="HR1"):
    return {"state_bill_id": state_bill_id, "state": state,
            "bill_number": bill_number, "status": status}


def test_status_alarm_fires_on_an_unmapped_code():
    rows = [_sb("1", "4"), _sb("2", "9", state="TX", bill_number="SB9")]
    out = ca.unmapped_state_statuses(rows)
    assert [(r["state_bill_id"], r["status"]) for r in out] == [("2", "9")]


def test_status_alarm_fires_on_codes_just_off_the_ramp():
    # 0 is what LegiScan uses for "N/A"; the collector stores a 0 as NULL today
    # (collectors/state.py), so a "0" arriving as a string means that mapping moved.
    # 7 is the first code past Failed. Both must fire rather than be absorbed.
    assert len(ca.unmapped_state_statuses([_sb("1", "0"), _sb("2", "7")])) == 2


def test_status_alarm_is_silent_on_null():
    # PA HR632's shape. Keyed on the page; not this section's subject.
    assert ca.unmapped_state_statuses([_sb("2159038", None, bill_number="HR632")]) == []


def test_status_alarm_is_silent_on_every_code_on_the_ramp():
    rows = [_sb(str(i), code) for i, code in enumerate(ca.STATE_BILL_STATUSES)]
    assert ca.unmapped_state_statuses(rows) == []


def test_status_alarm_is_silent_on_an_empty_table():
    assert ca.unmapped_state_statuses([]) == []


def test_status_vocabulary_is_the_pages_ramp():
    # The page's ramp lives in web/lib/statebill.ts, which Python cannot import. Read
    # the literal out of the source so the two cannot drift apart unnoticed.
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "web" / "lib" / "statebill.ts").read_text(
        encoding="utf-8")
    m = re.search(r"STAGE_ORDER: readonly StageCode\[\] = \[([^\]]*)\]", src)
    assert m, "STAGE_ORDER literal not found in web/lib/statebill.ts"
    assert tuple(re.findall(r'"([^"]+)"', m.group(1))) == ca.STATE_BILL_STATUSES


# --- section 8, the dead-lane alarm (unit 99, ruling 2b) --------------------------------

from datetime import datetime, timezone  # noqa: E402

NOW8 = datetime(2026, 9, 29, 10, 0, tzinfo=timezone.utc)


def test_the_dead_lane_bound_is_the_measured_one():
    """Silent across the 368 retained collect runs only if it exceeds their longest gap
    between row-writing runs, 23h06m58s (2026-08-06/07, the Turso 502)."""
    assert ca.COLLECT_SILENCE_MAX_HOURS == 24
    assert ca.COLLECT_SILENCE_MAX_HOURS * 3600 > 23 * 3600 + 6 * 60 + 58


@pytest.mark.parametrize("newest, dead", [
    ("2026-09-29T04:00:00+00:00", False),              # 6h: a normal read
    ("2026-09-28T10:00:01.5+00:00", False),            # just inside the bound
    ("2026-09-28T10:00:00+00:00", False),              # exactly the bound: not over it
    ("2026-09-28T09:59:59+00:00", True),               # over it
    ("2026-09-27T10:00:00Z", True),                    # a `Z` stamp reads the same
    (None, True),                                      # no row at all
    ("2026-09-29T10:00:30+00:00", False),              # 30s ahead: ordinary runner skew
    ("2026-09-29T11:00:00+00:00", False),              # an hour ahead: still tolerated
    ("2026-09-29T11:00:01+00:00", True),               # further: a broken writer clock
    ("2027-09-29T10:00:00+00:00", True),               # a year ahead must not silence it
])
def test_the_dead_lane_alarm_fires_only_past_the_bound_or_on_no_row(newest, dead):
    assert ca.lane_dead(ca.collect_silence_hours(newest, NOW8)) is dead


def _audit_db(tmp_path, with_table=True):
    import sqlite3
    c = sqlite3.connect(tmp_path / "a.db")
    if with_table:
        c.execute("CREATE TABLE channel_runs (run_id TEXT, channel TEXT, class TEXT, "
                  "evidence TEXT, written_at TEXT)")
    return c


def test_newest_channel_row_reads_the_max_and_survives_a_missing_table(tmp_path):
    c = _audit_db(tmp_path, with_table=False)
    assert ca.newest_channel_row(c) is None           # before the first unit 99 run
    c.execute("CREATE TABLE channel_runs (run_id TEXT, channel TEXT, class TEXT, "
              "evidence TEXT, written_at TEXT)")
    assert ca.newest_channel_row(c) is None           # a table with no row
    for i, at in enumerate(("2026-09-28T01:10:00+00:00", "2026-09-28T19:48:00+00:00",
                            "2026-09-28T13:55:00+00:00")):
        c.execute("INSERT INTO channel_runs VALUES (?, 'legislation', 'ok', '6 OK replies', ?)",
                  (str(i), at))
    assert ca.newest_channel_row(c) == "2026-09-28T19:48:00+00:00"
    # A local run's rows are not the collect lane, however new.
    for rid in ("local", "local.2"):
        c.execute("INSERT INTO channel_runs VALUES (?, 'litigation', 'ok', '1 OK reply', "
                  "'2026-09-28T23:00:00+00:00')", (rid,))
    assert ca.newest_channel_row(c) == "2026-09-28T19:48:00+00:00"
    c.execute("DELETE FROM channel_runs WHERE run_id NOT LIKE 'local%'")
    assert ca.newest_channel_row(c) is None               # only local rows: no lane row
    # tracker_uw writes a row every run and is no channel (Corey, 2026-12-20): its rows
    # never keep the alarm quiet, however new.
    c.execute("INSERT INTO channel_runs VALUES ('9', 'tracker_uw', 'unparsed', 'attempt 2 of 2', "
              "'2026-09-29T09:00:00+00:00')")
    c.execute("INSERT INTO channel_runs VALUES ('9', 'tracker_uw', 'ok', 'parsed 32 cases', "
              "'2026-09-29T09:00:00+00:00')")
    assert ca.newest_channel_row(c) is None
    for ch in ("legislation", "litigation", "executive", "news", "state"):
        c.execute("INSERT INTO channel_runs VALUES ('8', ?, 'ok', '', '2026-09-28T20:00:00+00:00')", (ch,))
        assert ca.newest_channel_row(c) == "2026-09-28T20:00:00+00:00"
        c.execute("DELETE FROM channel_runs WHERE run_id = '8'")
    c.close()


def test_newest_channel_row_raises_anything_but_a_missing_table():
    class Broken:
        def execute(self, *a, **k):
            raise RuntimeError("stream not found")
    with pytest.raises(RuntimeError):
        ca.newest_channel_row(Broken())


@pytest.mark.parametrize("newest, exit_code", [("fresh", 0), ("stale", 1), (None, 1),
                                                ("ahead", 1), ("skew", 0)])
def test_section_8_reaches_the_exit_code(tmp_path, monkeypatch, capsys, newest, exit_code):
    """main() offline: every other section empty and silent, so the exit code is
    section 8's alone. config.load_env and db.connect are replaced, so nothing here can
    reach the remote."""
    import db as dbmod
    path = str(tmp_path / "m.db")
    dbmod.init_db(path)
    conn = dbmod.connect(path)
    now = datetime.now(timezone.utc)
    from datetime import timedelta
    at = {"fresh": now.isoformat(),
          "stale": (now.replace(microsecond=0) - timedelta(hours=25)).isoformat(),
          "ahead": (now + timedelta(hours=3)).isoformat(),
          "skew": (now + timedelta(seconds=40)).isoformat()}.get(newest)
    if at:
        conn.execute("INSERT INTO channel_runs (run_id, channel, class, evidence, written_at) "
                     "VALUES ('1', 'legislation', 'ok', '6 OK replies', ?)", (at,))
        conn.commit()
    conn.close()
    monkeypatch.setattr(ca.config, "load_env", lambda *a, **k: None)
    real_connect = dbmod.connect
    monkeypatch.setattr(ca.db, "connect", lambda *a, **k: real_connect(path))
    monkeypatch.setattr(ca, "seeded_keys", lambda *a, **k: set())
    monkeypatch.setattr(ca, "load_tracker_seeds", lambda *a, **k: [])
    monkeypatch.setattr(ca, "load_acks", lambda *a, **k: [])
    assert ca.main() == exit_code
    out = capsys.readouterr().out
    assert f"[8] DEAD-LANE ALARM -- no collect run has written a channel's channel_runs row for over " \
           f"24h: {exit_code}  (expect 0)" in out
    if newest is None:
        assert "FIRES  channel_runs holds no channel's collect-run row" in out
    elif newest == "stale":
        assert "FIRES  collect has written nothing for over 25h00m" in out
    elif newest == "ahead":
        assert "AHEAD of now: a writer clock is wrong" in out
        assert "-" not in out.split("newest collect-run row")[1].split("ago")[0].split(", ")[1]
    elif newest == "skew":
        assert ", 0h00m ago." in out


@pytest.mark.parametrize("status, exit_code", [("terminated", 1), ("pending", 0)])
def test_a_lapsed_acknowledgement_reaches_section_1s_count_and_the_exit_code(
        tmp_path, monkeypatch, capsys, status, exit_code):
    """main() offline, every other section empty and silent: West Virginia's row fires,
    and its acknowledgement unblocks when the source terminates. Terminated, the entry
    lapses and the audit exits 1 with section 1 at 1 (Corey's ruling, 2026-12-11). Pending,
    the entry holds, the row prints BLOCKED and the audit exits 0, the control that shows
    the register still works. config.load_env and db.connect are replaced, so nothing here
    can reach the remote."""
    import db as dbmod
    path = str(tmp_path / "s1.db")
    dbmod.init_db(path)
    conn = dbmod.connect(path)
    conn.execute("INSERT INTO cases (case_id, caption, court, docket_number, status, "
                 "entries_synced_at) VALUES ('72335259', 'United States v. Warner', "
                 "'Southern District of West Virginia', '2:26-cv-00156', ?, "
                 "'2026-10-17T04:41:24+00:00')", (status,))
    conn.execute("INSERT INTO channel_runs (run_id, channel, class, evidence, written_at) "
                 "VALUES ('1', 'legislation', 'ok', '8 OK replies', ?)",
                 (datetime.now(timezone.utc).isoformat(),))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ca.config, "load_env", lambda *a, **k: None)
    real_connect = dbmod.connect
    monkeypatch.setattr(ca.db, "connect", lambda *a, **k: real_connect(path))
    monkeypatch.setattr(ca, "seeded_keys", lambda *a, **k: set())
    monkeypatch.setattr(ca, "load_tracker_seeds", lambda *a, **k: [])
    # review_by stays in the future, so the condition alone decides the lapse.
    monkeypatch.setattr(ca, "load_acks", lambda *a, **k: [
        _ack(review_by=date.today() + timedelta(days=30))])
    assert ca.main() == exit_code
    out = capsys.readouterr().out
    assert f"[1] RECONCILIATION ALARM -- unseeded and unlinked: {exit_code}  (expect 0)" in out
    if status == "terminated":
        assert "0 acknowledged-blocked and excluded from the count, 1 lapsed and counted." in out
        assert "LAPSED 72335259" in out
        assert "condition fired -- source_terminated -- counted again" in out
        # Counted once and printed once: under LAPSED with its reason, never as FIRES too.
        assert "FIRES  72335259" not in out
    else:
        assert "1 acknowledged-blocked and excluded from the count, 0 lapsed and counted." in out
        assert "BLOCKED 72335259" in out


@pytest.mark.parametrize("successor, exit_code", [(False, 0), (True, 1)])
def test_successor_held_reaches_section_1_through_main(
        tmp_path, monkeypatch, capsys, successor, exit_code):
    """main() offline, every other section empty and silent: Utah's district row fires
    and its entry waits on ca10 26-4170. With no row there the entry holds, the row prints
    BLOCKED with the court and docket it waits on, and the audit exits 0. With the
    successor's row written as the bind writes it, and seeded, the entry lapses and the
    audit exits 1 on the district row, so main() builds `held` off every cases row."""
    import db as dbmod
    path = str(tmp_path / "s1.db")
    dbmod.init_db(path)
    conn = dbmod.connect(path)
    insert = ("INSERT INTO cases (case_id, caption, court, docket_number, status, "
              "entries_synced_at) VALUES (?, ?, ?, ?, ?, '2026-12-24T06:21:33+00:00')")
    conn.execute(insert, ("72334921", "United States v. Henderson", "District of Utah",
                          "2:26-cv-00166", "terminated"))
    if successor:
        conn.execute(insert, ("75000001", "United States v. Utah", "Tenth Circuit",
                              "26-4170", "pending"))
    conn.execute("INSERT INTO channel_runs (run_id, channel, class, evidence, written_at) "
                 "VALUES ('1', 'legislation', 'ok', '8 OK replies', ?)",
                 (datetime.now(timezone.utc).isoformat(),))
    conn.commit()
    conn.close()
    monkeypatch.setattr(ca.config, "load_env", lambda *a, **k: None)
    real_connect = dbmod.connect
    monkeypatch.setattr(ca.db, "connect", lambda *a, **k: real_connect(path))
    monkeypatch.setattr(ca, "seeded_keys", lambda *a, **k: {("26-4170", "Tenth Circuit")})
    monkeypatch.setattr(ca, "load_tracker_seeds", lambda *a, **k: [])
    monkeypatch.setattr(ca, "load_acks", lambda *a, **k: [
        _successor_ack(review_by=date.today() + timedelta(days=30))])
    assert ca.main() == exit_code
    out = capsys.readouterr().out
    assert f"[1] RECONCILIATION ALARM -- unseeded and unlinked: {exit_code}  (expect 0)" in out
    if successor:
        assert "0 acknowledged-blocked and excluded from the count, 1 lapsed and counted." in out
        assert "LAPSED 72334921" in out
        assert ("condition fired -- successor_held, ca10 26-4170 held as 75000001 "
                "-- counted again") in out
        assert "FIRES  72334921" not in out
    else:
        assert "1 acknowledged-blocked and excluded from the count, 0 lapsed and counted." in out
        assert "BLOCKED 72334921" in out
        assert "unblocks when: successor_held (ca10 26-4170)" in out


def test_derived_drift_follows_the_entry_not_the_stale_row(tmp_path):
    """Nevada 72026664 on the real schema: the court re-dated an entry from Aug 24 to Aug
    20. The stale Aug 24 row stays (R1 keeps every row), so MAX over the rows reads Aug 24
    while the entry reads Aug 20. The column follows the entry, and section 4 agrees."""
    import db
    from collectors import litigation as lit
    dbp = str(tmp_path / "n.db")
    db.init_db(dbp)
    conn = db.connect(dbp)
    conn.execute("INSERT INTO sources (id, name, channel, kind, admiralty_source, admiralty_info)"
                 " VALUES ('courtlistener', 'CL', 'litigation', 'api', 'A', '1')")
    conn.execute("INSERT INTO cases (case_id, caption, status) VALUES ('72026664', 'c', 'terminated')")
    e = {"id": 9, "description": "USCA Order Time Schedule", "recap_documents": []}
    lit.write_entries(conn, "72026664", "c", None, [{**e, "date_filed": "2026-08-24"}], [], [])
    lit.write_entries(conn, "72026664", "c", None, [{**e, "date_filed": "2026-08-20"}], [], [])
    conn.commit()
    assert conn.execute("SELECT MAX(entry_at) FROM case_entries").fetchone()[0] == "2026-08-24T00:00:00"
    assert conn.execute("SELECT latest_entry_at FROM cases").fetchone()[0] == "2026-08-20T00:00:00"
    assert ca.derived_drift(conn) == []
    conn.execute("UPDATE cases SET latest_entry_at = '2026-08-24T00:00:00'")   # the old rule
    assert [r["case_id"] for r in ca.derived_drift(conn)] == ["72026664"]
