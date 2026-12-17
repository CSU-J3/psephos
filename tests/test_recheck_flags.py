"""The recheck flags (Corey's ruling (3), 2026-09-29): the order-like test, the id
watermark, the measurement, and the standing-issue comment worded as a flag.

THE TEST IS PINNED TO ITS MEASUREMENTS. The D0 of 2026-09-29 labelled every row of its
window (2026-09-15..09-28, 251 held entries, public docket text) and measured its proposed
test, V4, at 15 flags, 8 true, 7 false, 0 missed, against the naive test's 51 flags and 1
miss. Point 5 widened the test (Corey, 2026-12-16), and the window re-measures it at 17
flags, 8 true, 9 false, 0 missed; tests/test_recheck_flags_widened.py pins it to the D0 of
2026-12-16. A change to the patterns that moves those numbers fails here and has to be
argued as a re-measurement.

Pure: no database, no network. Run: pytest tests/test_recheck_flags.py
"""
from __future__ import annotations

import collections
import copy
import json
import sqlite3
from pathlib import Path

import pytest

from tools import recheck_flags as rf

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "recheck_flags_window.json")
                     .read_text(encoding="utf-8"))
ROWS = FIXTURE["rows"]
OPERATIVE = set(FIXTURE["operative"])


def _by_docket(rows):
    out = collections.defaultdict(list)
    for r in rows:
        out[str(r["case_id"])].append(r)
    return out


# --- the test, against its measurement ---------------------------------------------------

def test_the_widened_test_re_measures_the_d0_window():
    """V4 flagged 15 here, 8 true and 7 false. The widened test adds the Sixth Circuit's
    abeyance order (PROTECT gained "abeyance") and its short form, which reads through it;
    neither bears on a claim, so both are false, and nothing is missed."""
    by = _by_docket(ROWS)
    flagged = {r["id"] for r in ROWS if rf.classify(r, by[str(r["case_id"])])}
    assert len(ROWS) == 251
    assert len(flagged) == 17
    assert len(flagged & OPERATIVE) == 8          # every operative entry in the window
    assert len(flagged - OPERATIVE) == 9
    assert not OPERATIVE - flagged                  # 0 missed
    assert {90952, 90567} <= flagged - OPERATIVE


def test_the_naive_count_is_the_d0s_baseline():
    naive = {r["id"] for r in ROWS if rf.naive(r["description"])}
    assert len(naive) == 51
    assert OPERATIVE - naive == {91411}            # the Supreme Court stay it cannot see


def test_the_supreme_court_stay_letter_flags_through_the_disposition_pattern():
    r = next(r for r in ROWS if r["id"] == 91411)
    assert not rf._headed(r["description"])        # not headed as an order ...
    assert rf.order_like_text(r["description"])     # ... but a disposition


NOA_92175 = (
    "NOTICE OF APPEAL as to 156 Memorandum & ORDER by Derek Kan, Amber McReynolds, David "
    "Steiner, Ronald Stroman, Daniel Tangherlini, Doug Tulino, United States Postal Service. "
    "Fee Status: US Government. NOTICE TO COUNSEL: A Transcript Report/Order Form, which can "
    "be downloaded from the First Circuit Court of Appeals web site at "
    "http://www.ca1.uscourts.gov MUST be completed and submitted to the Court of Appeals.")


def test_the_notice_of_appeal_exemption_is_what_keeps_a_real_notice():
    n = rf.norm(NOA_92175)
    assert rf.PROCEDURAL.search(n) and not rf.PROTECT.search(n)   # trimmed but for it
    assert rf.order_like_text(NOA_92175)


@pytest.mark.parametrize("desc, expected", [
    ("ORDER granting motion to dismiss", True),
    ("Judge Indira Talwani: ELECTRONIC ORDER entered granting preliminary injunction", True),
    ("NOTICE OF APPEAL TO DC CIRCUIT COURT as to 217 Order", True),
    (NOA_92175, True),                    # kept only by the notice-of-appeal exemption
    ("NOTICE OF Interlocutory APPEAL (26-1429) to Ninth Circuit re 126 Order", True),
    ("PER CURIAM: the district court's decision is summarily affirmed", True),  # bare head
    ("MINUTE ORDER admitting counsel pro hac vice", False),
    ("ORDER extending time to file the reply brief", False),
    ("ORDER denying motion for extension, and staying the injunction", True),        # protected
    ("MOTION for Order to Show Cause", False),       # a party's motion, not an order
    ("Transcript report/order form filed", False),
    ("This entry has been removed from the docket. ORDER granting", False),
    ("ENTERED IN ERROR. Application for stay was granted", False),  # the guard, on DISPO
    ("LETTER received from the Clerk of the Supreme Court: application for stay was granted", True),
])
def test_order_like_text(desc, expected):
    assert rf.order_like_text(desc) is expected


def test_a_short_form_takes_its_twins_verdict_either_way_or_is_unreadable():
    url1 = "https://www.courtlistener.com/docket/1/305/x/"
    url2 = "https://www.courtlistener.com/docket/1/306/x/"
    pos_long = {"id": 1, "case_id": "1", "entry_at": "2026-09-29", "document_url": url1,
                "description": "ORDER granting defendants' emergency motion to stay the "
                               "preliminary injunction pending appeal"}
    pos_short = {"id": 2, "case_id": "1", "entry_at": "2026-09-29", "document_url": url1,
                 "description": "Order on Motion to Stay"}
    neg_long = {"id": 3, "case_id": "1", "entry_at": "2026-09-29", "document_url": url2,
                "description": "ORDER denying the non-party's motion to intervene as a "
                               "defendant in this action"}
    neg_short = {"id": 4, "case_id": "1", "entry_at": "2026-09-29", "document_url": url2,
                 "description": "Order filed"}
    lone = {"id": 5, "case_id": "1", "entry_at": "2026-09-29",
            "description": "Order on Motion to Enforce Judgment", "document_url": None}
    rows = [pos_long, pos_short, neg_long, neg_short, lone]
    assert not rf.is_short(pos_long["description"]) and not rf.is_short(neg_long["description"])
    assert rf.order_like_text(pos_short["description"])
    assert rf.order_like_text(neg_short["description"])
    assert rf.classify(pos_short, rows) == "flag"     # inherits a positive twin
    assert rf.classify(neg_short, rows) is None        # inherits a negative twin
    assert rf.classify(lone, rows) == "unreadable"     # no twin: flagged, content in the PDF


# --- the watermark ----------------------------------------------------------------------

def _reading(docket="1", through=10, verdicts=None):
    return {"gate": "g", "docket": docket, "read_on": "2026-09-29", "through_entry_id": through,
            "through_entry_at": "2026-09-28", "verdicts": verdicts or {}}


def test_only_entries_above_the_watermark_flag_and_a_twin_below_it_still_counts():
    rows = {"1": [
        {"id": 5, "case_id": "1", "entry_at": "2026-09-01", "description": "ORDER granting stay",
         "document_url": None},
        {"id": 9, "case_id": "1", "entry_at": "2026-09-28", "description":
         "ORDER granting the States' motion for leave to file an amicus brief supporting "
         "appellees", "document_url":
         "https://www.courtlistener.com/docket/1/40/x/"},
        {"id": 11, "case_id": "1", "entry_at": "2026-09-28", "description": "Order filed",
         "document_url": "https://www.courtlistener.com/docket/1/40/x/"},
        {"id": 12, "case_id": "1", "entry_at": "2026-09-29", "description":
         "MEMORANDUM OPINION AND ORDER vacating the injunction", "document_url": None},
    ]}
    [res] = rf.flags([_reading()], rows)
    assert [x["id"] for x in res["flagged"]] == [12]  # 5 is read; 11's twin (9) is noise
    assert res["above"] == 2 and res["naive"] == 2 and res["max_id"] == 12
    assert res["max_entry_at"] == "2026-09-29" and res["ahead"] is False


def test_the_entry_at_the_watermark_is_read_not_flagged():
    rows = {"1": [
        {"id": 10, "case_id": "1", "entry_at": "2026-09-28",
         "description": "ORDER granting stay pending appeal", "document_url": None},
        {"id": 12, "case_id": "1", "entry_at": "2026-09-29",
         "description": "MEMORANDUM OPINION AND ORDER vacating the injunction", "document_url": None},
    ]}
    [res] = rf.flags([_reading()], rows)             # through_entry_id == 10
    assert [x["id"] for x in res["flagged"]] == [12]


def test_a_watermark_above_the_held_record_is_named_not_silent():
    rows = {"1": [{"id": 5, "case_id": "1", "entry_at": "2026-09-01",
                   "description": "ORDER granting stay", "document_url": None}]}
    [res] = rf.flags([_reading(through=900)], rows)
    assert res["ahead"] is True and res["flagged"] == []
    lines = rf.report_lines([res], collections.Counter())
    assert any("WATERMARK AHEAD OF THE RECORD" in ln for ln in lines)


# --- the register's readings ------------------------------------------------------------

def test_the_real_registers_readings_are_well_formed():
    gates = rf.load_gates()
    assert rf.reading_problems(gates) == []
    listed = {(g["id"], str(c)) for g in rf.listed_gates(gates) for c in g["record_instruments"]}
    assert {(r["gate"], r["docket"]) for r in rf.readings(gates)} == listed


@pytest.mark.parametrize("plant, needle", [
    (lambda g: g.pop("record_read"), "carries no record_read"),
    (lambda g: g["record_read"].append(dict(g["record_read"][0])), "has 2 readings"),
    (lambda g: g["record_read"][0].update(docket="1"), "is not in record_instruments"),
    (lambda g: g["record_read"][0].update(through_entry_id="9"), "non-negative integer"),
    (lambda g: g["record_read"][0].update(verdicts={5: "maybe"}), "verdict 5"),
    (lambda g: g["record_read"][0].update(extra=1), "unknown keys"),
    (lambda g: g["record_read"][0].update(read_on="2026-9-29"), "YYYY-MM-DD"),
    (lambda g: g["record_read"][0].pop("through_entry_at"), "missing"),
])
def test_a_malformed_reading_is_named(plant, needle):
    gates = copy.deepcopy(rf.load_gates())
    g = next(g for g in gates if g.get("record_instruments"))
    plant(g)
    problems = rf.reading_problems(gates)
    assert any(needle in p for p in problems), problems
    with pytest.raises(ValueError):
        rf.compute(None, gates)                     # refuses before touching a connection


def test_the_tally_counts_every_recorded_verdict():
    gates = [{"record_read": [{"verdicts": {1: "operative", 2: "noise"}}, {"verdicts": {}}]},
             {"record_read": [{"verdicts": {3: "noise", 4: "missed"}}]}, {"id": "x"}]
    assert rf.tally(gates) == collections.Counter(operative=1, noise=2, missed=1)


# --- count-once (Corey, 2026-12-11, in the tally 2026-12-12) -------------------------------

def test_a_same_day_mandate_counts_once_with_its_judgment():
    """94258's clerk's judgment and 94259's mandate issued forthwith, Dec 9: the mandate
    takes the judgment's verdict and the pair counts once. A later-day mandate (93684 on
    the TRO appeals, Oct 30) is no pair and keeps its own count."""
    gates = [{"record_read": [
        {"verdicts": {94258: "operative", 94259: "operative", 94090: "duplicate"},
         "counts_once": {94259: 94258}},
        {"verdicts": {93545: "noise", 93546: "noise", 93684: "noise"},
         "counts_once": {93546: 93545}}]}]
    c = rf.tally(gates)
    assert (c["operative"], c["noise"], c["duplicate"], c[rf.COUNTED_ONCE]) == (1, 2, 1, 2)
    line = rf.report_lines([], c)[1]
    assert "verdicts so far: 4 (1 operative, 2 noise, 0 missed, 1 duplicate, 0 unread)" in line
    assert "2 same-day mandate(s) or copies counted once" in line and "3 distinct, 2 of them noise" in line
    assert "30+ distinct verdicts" in line


@pytest.mark.parametrize("pairs, needle", [
    ({101: 100}, "pairs noise with operative"),
    ({101: 999}, "names an id with no verdict"),
    ({101: 101}, "two different entry ids"),
    ({101: 102, 102: 100}, "chains through 102"),
    ([101, 100], "must map a folded entry's id"),
    ({101: [102]}, "two different entry ids"),     # assert-gates.mjs refuses the same
    ({101: 102.0}, "two different entry ids"),
])
def test_a_malformed_pair_is_named(pairs, needle):
    gates = copy.deepcopy(rf.load_gates())
    g = next(g for g in gates if g.get("record_instruments"))
    g["record_read"][0]["verdicts"] = {100: "operative", 101: "noise", 102: "noise"}
    g["record_read"][0]["counts_once"] = pairs
    problems = rf.reading_problems(gates)
    assert any(needle in p for p in problems), problems
    with pytest.raises(ValueError):
        rf.compute(None, gates)


def _two_docket_gate(order_verdicts, copy_verdicts, copy_pairs, order_pairs=None):
    """A gate this test writes: two listed dockets, the order on the first, its copy on the
    second (count-once widened, Corey, 2026-12-16)."""
    def reading(docket, verdicts, pairs):
        r = {"docket": docket, "read_on": "2026-12-16", "through_entry_id": 900,
             "through_entry_at": "2026-12-15", "verdicts": verdicts}
        if pairs is not None:
            r["counts_once"] = pairs
        return r
    return [{"id": "g", "kind": "authored", "status": "active", "record_instruments": [1, 2],
             "record_read": [reading("1", order_verdicts, order_pairs),
                             reading("2", copy_verdicts, copy_pairs)]}]


def test_a_dockets_copy_counts_once_with_the_order_on_another_docket():
    """26-1774's judgment of Dec 15 is held on its own docket and again on the D. Mass.
    docket: the copy takes the order's verdict from the other reading and counts once."""
    gates = _two_docket_gate({800: "operative"}, {801: "operative", 802: "noise"}, {801: 800})
    assert rf.reading_problems(gates) == []
    c = rf.tally(gates)
    assert (c["operative"], c["noise"], c[rf.COUNTED_ONCE]) == (1, 1, 1)


@pytest.mark.parametrize("order_v, copy_v, copy_pairs, order_pairs, needle", [
    ({800: "operative"}, {801: "noise"}, {801: 800}, None, "pairs noise with operative"),
    ({800: "operative"}, {801: "operative"}, {801: 799}, None,
     "names an id with no verdict on this gate's readings"),
    ({800: "operative", 801: "operative"}, {}, {801: 800}, None,
     "names an id with no verdict on this reading"),
    ({800: "operative", 803: "operative"}, {801: "operative"}, {801: 800}, {800: 803},
     "chains through 800"),
])
def test_a_cross_docket_pair_keeps_every_check(order_v, copy_v, copy_pairs, order_pairs, needle):
    problems = rf.reading_problems(_two_docket_gate(order_v, copy_v, copy_pairs, order_pairs))
    assert any(needle in p for p in problems), problems


def test_an_order_on_another_gate_is_no_pair():
    """The lookup widens to the copy's own gate and no further."""
    gates = (_two_docket_gate({800: "operative"}, {}, None)
             + [{**_two_docket_gate({}, {801: "operative"}, {801: 800})[0], "id": "h"}])
    problems = rf.reading_problems(gates)
    assert any("h: record_read[1]: counts_once 801: 800 names an id with no verdict on this "
               "gate's readings" in p for p in problems), problems


def test_a_pair_key_with_no_value_is_absent():
    """`counts_once:` left empty after a pair is deleted reads as no pairs, here and in
    assert-gates.mjs alike."""
    gates = copy.deepcopy(rf.load_gates())
    g = next(g for g in gates if g.get("record_instruments"))
    g["record_read"][0]["counts_once"] = None
    assert rf.reading_problems(gates) == []


def test_a_moved_reading_keeps_its_pairs():
    result = _result([12])
    result[0]["verdicts"] = {7: "operative", 8: "operative"}
    result[0]["counts_once"] = {8: 7}
    assert "    counts_once:\n      8: 7" in rf.fragment(result)


# --- the report and the comment -----------------------------------------------------------

def _result(flagged_ids, kind="flag"):
    return [{**_reading(), "held": 3, "max_id": 12, "max_entry_at": "2026-09-29", "above": 2,
             "naive": 1, "flagged": [{"id": i, "case_id": "1", "entry_at": "2026-09-29",
                                       "description": "ORDER vacating | the injunction",
                                       "document_url": None, "kind": kind}
                                      for i in flagged_ids]}]


def test_the_report_line_says_report_not_alarm_and_carries_the_naive_count():
    lines = rf.report_lines(_result([12]), collections.Counter(noise=2))
    assert lines[0].startswith("  [9] RECHECK FLAGS")
    assert "a report, not an alarm" in lines[0] and "naive count beside it: 1" in lines[0]
    assert "verdicts so far: 2" in lines[1] and rf.PERIOD_END in lines[1]
    assert any("FLAG 12" in ln for ln in lines)


def test_the_comment_is_worded_as_a_flag_and_posts_only_what_is_new():
    body = rf.comment_body(_result([12, 13]), set(), "https://example.invalid/run/1")
    assert body.startswith("cc @CSU-J3")
    assert "not a failure" in body and "never turns a run red" in body
    assert "fail" not in body.lower().replace("not a failure", "")
    assert rf.posted_ids(body) == {12, 13}
    assert "ORDER vacating / the injunction" in body  # a pipe cannot break the table
    # Posted once, not again; a new id alone is posted next time.
    assert rf.comment_body(_result([12, 13]), rf.posted_ids(body)) is None
    again = rf.comment_body(_result([12, 13, 14]), rf.posted_ids(body))
    assert rf.posted_ids(again) == {14}


def test_a_recorded_verdict_shows_in_the_comment_and_is_not_asked_again():
    result = _result([12, 13])
    result[0]["verdicts"] = {12: "duplicate"}
    body = rf.comment_body(result, set())
    assert "[verdict recorded: duplicate]" in body and "not marked recorded" in body
    result[0]["verdicts"] = {12: "duplicate", 13: "operative"}
    body = rf.comment_body(result, set())
    assert "nothing is asked" in body and "Reply with" not in body
    assert rf.posted_ids(body) == {12, 13}       # still posted: the delivery proof


def test_an_unreadable_flag_says_its_content_is_only_in_the_pdf():
    body = rf.comment_body(_result([12], kind="unreadable"), set())
    assert "content only in the PDF" in body


def test_the_fragment_carries_the_held_record_and_a_verdict_slot_per_flag():
    frag = rf.fragment(_result([12]))
    assert '  - docket: "1"' in frag and "through_entry_id: 12" in frag
    assert "12: operative | noise" in frag


def test_verdicts_accumulate_when_a_reading_moves():
    """The measurement is the period's: a moved reading keeps the verdicts its docket
    already carries, and a flag already given a verdict gets no second slot."""
    result = _result([12, 13])
    result[0]["verdicts"] = {7: "operative", 12: "noise"}
    frag = rf.fragment(result)
    assert "      7: operative" in frag and "      12: noise" in frag
    assert "12: operative | noise" not in frag and "13: operative | noise" in frag


# --- the no-claim-order watch (Corey, 2026-09-29) ------------------------------------------

def _ncl_seed(read_through="2026-09-20", case_id="555"):
    return {"case_id": case_id, "category": "executive-order",
            "gate_coverage": {"unlisted": "no-claim-order", "read_through": read_through,
                              "ruled": "test, 2026-09-20"}}


def test_a_no_claim_order_docket_is_watched_from_its_read_through_date():
    [r] = rf.reason_readings([_ncl_seed(), {"case_id": "1", "category": "voter-data"},
                              {"case_id": "2", "gate_coverage": {  # dated, so only its kind excludes it
                                  "unlisted": "consolidated", "into": "3", "read_through": "2026-09-20"}}])
    assert r["docket"] == "555" and r["reason"] is True and r["through_entry_at"] == "2026-09-20"
    rows = {"555": [
        {"id": 900, "case_id": "555", "entry_at": "2026-09-19",   # read before the date
         "description": "ORDER granting preliminary injunction", "document_url": None},
        {"id": 901, "case_id": "555", "entry_at": "2026-09-20",   # filed ON the date: read
         "description": "ORDER denying stay", "document_url": None},
        {"id": 950, "case_id": "555", "entry_at": "2026-09-25",   # the planted order after it
         "description": "MEMORANDUM OPINION AND ORDER vacating the rule", "document_url": None},
        {"id": 951, "case_id": "555", "entry_at": "2026-09-26",
         "description": "MINUTE ORDER granting pro hac vice", "document_url": None},
    ]}
    [res] = rf.flags([r], rows)
    assert [x["id"] for x in res["flagged"]] == [950]
    assert res["above"] == 2 and res["ahead"] is False
    lines = rf.report_lines([res], collections.Counter())
    assert any("NEEDS RE-RULING" in ln for ln in lines)
    body = rf.comment_body([res], set())
    assert "no-claim-order reason on 555 needs re-ruling" in body and rf.posted_ids(body) == {950}
    assert "re-rule the reason" in rf.fragment([res])


def _conn(rows):
    """An in-memory connection shaped like db.connect()'s: case_entries, rows by name."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE case_entries (id INTEGER, case_id TEXT, entry_at TEXT, "
                 "description TEXT, document_url TEXT)")
    conn.executemany("INSERT INTO case_entries VALUES (?,?,?,?,?)", rows)
    return conn


def test_compute_joins_a_no_claim_order_docket_to_the_listed_ones():
    """The production path -- coverage_audit section 9 and audit.yml's comment step both go
    through compute() -- not only the pure pieces."""
    conn = _conn([(900, "555", "2026-09-19", "ORDER granting stay", None),
                  (950, "555", "2026-09-25", "MEMORANDUM OPINION AND ORDER vacating the rule", None)])
    res = rf.compute(conn, rf.load_gates(), seeds=[_ncl_seed()])
    reason = [r for r in res if r.get("reason")]
    assert [(r["docket"], [x["id"] for x in r["flagged"]]) for r in reason] == [("555", [950])]
    assert len(res) == len(rf.readings(rf.load_gates())) + 1


def test_load_seeds_reads_the_litigation_seeds(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text("litigation:\n  seed_cases:\n    - case_id: '555'\n      gate_coverage:\n"
                 "        unlisted: no-claim-order\n        read_through: '2026-09-20'\n"
                 "        ruled: test\n", encoding="utf-8")
    [s] = rf.load_seeds(p)
    assert s["case_id"] == "555" and rf.reason_readings([s])[0]["through_entry_at"] == "2026-09-20"


def test_a_no_claim_order_reasons_verdicts_ride_on_it_and_count():
    seed = _ncl_seed()
    seed["gate_coverage"]["verdicts"] = {950: "operative", 951: "noise"}
    [r] = rf.reason_readings([seed])
    assert r["verdicts"] == {950: "operative", 951: "noise"}
    assert rf.tally([], [seed]) == collections.Counter(operative=1, noise=1)
    frag = rf.fragment([{**r, "held": 2, "max_id": 952, "max_entry_at": "2026-09-27", "above": 3,
                         "naive": 1, "ahead": False, "flagged": [
                             {"id": 950, "entry_at": "2026-09-25", "description": "ORDER", "kind": "flag"},
                             {"id": 952, "entry_at": "2026-09-27", "description": "ORDER", "kind": "flag"}]}])
    assert "#     950: operative" in frag and f"#     952: {rf.SLOT}" in frag


def test_unread_stays_open_after_the_reading_moves_past_it():
    moved = [{**_reading(through=200, verdicts={101: "unread", 102: "noise"}),
              "held": 5, "max_id": 200, "max_entry_at": "2026-09-30", "above": 0, "naive": 0,
              "ahead": False, "flagged": []}]
    lines = rf.report_lines(moved, collections.Counter(unread=1, noise=1))
    assert any("UNREAD, STILL OPEN: 101" in ln for ln in lines)
    assert not any("STILL OPEN: 102" in ln for ln in lines)
    assert "101: unread    # STILL OPEN" in rf.fragment(moved)


@pytest.mark.parametrize("verdict", ["operative", "noise", "missed", "duplicate", "unread"])
def test_the_ruled_verdict_classes_are_accepted(verdict):
    gates = copy.deepcopy(rf.load_gates())
    g = next(g for g in gates if g.get("record_instruments"))
    g["record_read"][0]["verdicts"] = {1: verdict}
    assert rf.reading_problems(gates) == []
    assert rf.tally(gates)[verdict] >= 1


def test_a_flag_already_given_a_verdict_shows_it_in_the_report():
    result = _result([12, 13])
    result[0]["verdicts"] = {12: "duplicate"}
    lines = rf.report_lines(result, collections.Counter(duplicate=1))
    assert any("FLAG 12" in ln and "[verdict: duplicate]" in ln for ln in lines)
    assert any("FLAG 13" in ln and "verdict:" not in ln for ln in lines)
