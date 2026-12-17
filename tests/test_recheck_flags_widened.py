"""Point 5's widened order-like test (Corey's rulings of 2026-12-16) on its static fixtures:
the D0 of 2026-12-16's agreed labels, 792 entries labelled blind by three lenses, and the
15 distinct verdicts of V4's period (tests/fixtures/recheck_flags_widened.json).

THE TEST IS PINNED TO THIS MEASUREMENT, as V4 was to its window. Each record carries the
widened test's reading as built, so a change to the patterns that moves one fails here and
is argued as a re-measurement. The two periods the report prints are tested here too.

Pure: no database, no network, and no live file. Run: pytest tests/test_recheck_flags_widened.py
"""
from __future__ import annotations

import collections
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from tools import recheck_flags as rf

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "recheck_flags_widened.json")
                     .read_text(encoding="utf-8"))
D0 = FIXTURE["d0"]
PERIOD = {p["id"]: p for p in FIXTURE["period"]}


def read(rec: dict) -> str | None:
    """The widened test on a fixture record, against the rows its twin rule reads."""
    return rf.classify(rec["row"], [rec["row"]] + rec["context"])


def tagged(tag: str) -> list[dict]:
    return [r for r in D0 if tag in r["tags"]]


# --- the measurement ----------------------------------------------------------------------

def test_the_fixture_holds_the_d0_and_the_period():
    assert collections.Counter(r["outcome"] for r in D0) == {"worthy": 24, "split": 30, "skip": 738}
    assert collections.Counter(p["verdict"] for p in PERIOD.values()) == {"operative": 7, "noise": 8}


def test_every_record_reads_as_measured():
    moved = [(r["key"], r["kind"], read(r)) for r in D0 if read(r) != r["kind"]]
    moved += [(i, p["kind"], read(p)) for i, p in PERIOD.items() if read(p) != p["kind"]]
    assert moved == []


def test_every_flag_worthy_record_flags():
    assert [r["key"] for r in D0 if r["outcome"] == "worthy" and not read(r)] == []


def test_the_flagged_skips_stay_within_the_measured_thirteen():
    assert sum(1 for r in D0 if r["outcome"] == "skip" and read(r)) <= 13
    assert sum(1 for r in D0 if r["outcome"] == "split" and read(r)) == 15


def test_the_periods_operative_verdicts_flag_and_only_94115_unflags():
    """12-12's ruling 3 has the re-test unflag the noise verdicts; it gives way where no form
    separates them from an operative order (Corey, 2026-12-16), and each kept one carries
    its reason."""
    assert [i for i, p in PERIOD.items() if p["verdict"] == "operative" and not read(p)] == []
    assert sorted(i for i, p in PERIOD.items() if p["verdict"] == "noise" and not read(p)) == [94115]
    kept = {i: p["kept_flagged"] for i, p in PERIOD.items() if "kept_flagged" in p}
    assert sorted(kept) == [93406, 93545, 93554, 93684, 93685, 93769, 94031]
    assert all(read(PERIOD[i]) and reason for i, reason in kept.items())


# --- the rulings of 2026-12-16, each on the D0's own records ---------------------------------

def test_the_head_misses_flag_past_leading_markup_and_modifiers():
    """V4 read none of these as headed: "///", "(Text-Only)", "EO:", "*AMENDED by (Doc. 50 )",
    "ENDORSED", "MEMORANDUM DECISION AND", "AMENDED CLERK'S", "NOTICE OF CIVIL APPEAL"."""
    recs = tagged("head_miss")
    assert len(recs) == 15 and {r["outcome"] for r in recs} == {"worthy"}
    assert [r["key"] for r in recs if read(r) != "flag"] == []


def test_notices_of_appeal_and_of_voluntary_dismissal_flag_and_a_motion_does_not():
    assert [r["key"] for r in tagged("dismissal_notice") if read(r) != "flag"] == []
    assert [r["key"] for r in tagged("motion_to_stay") if read(r)] == []


def test_abeyance_is_protected():
    [r] = tagged("abeyance")
    n = rf.norm(r["row"]["description"])
    assert rf.PROCEDURAL.search(n) and rf.protected(n) and read(r) == "flag"


def test_a_summary_judgment_motions_name_protects_nothing():
    assert len(tagged("sj_name_only")) == 3
    assert [r["key"] for r in tagged("sj_name_only") if read(r)] == []


@pytest.mark.parametrize("desc, expected", [
    # an order deciding the motion keeps its protection, however it words the ruling
    ("ORDER granting in part and denying in part 45 Motion for Summary Judgment; a status "
     "conference is set for 1/5/2027", True),
    ("ORDER granting the State of Washington's Motion for Summary Judgment and directing the "
     "parties to file a joint status report", True),
    ("Judge Indira Talwani: ELECTRONIC ORDER entered allowing 45 Motion for Summary Judgment "
     "and denying 50 Motion to Strike; a status conference is set for 1/20/2027.", True),
    ("MINUTE ORDER: Upon consideration of Plaintiffs' 20 Motion for Summary Judgment, it is "
     "hereby ORDERED that the motion is GRANTED. The parties shall file a joint status report.",
     True),
    ("ORDER ON CROSS-MOTIONS FOR SUMMARY JUDGMENT. Plaintiffs' motion is GRANTED. The parties "
     "shall file a joint status report by 1/15/2027.", True),
    ("MEMORANDUM AND ORDER on Cross-Motions for Summary Judgment and Motions to Seal", True),
    # a scheduling, extension or amicus order naming it does not
    ("ORDER setting a briefing schedule on 45 Motion for Summary Judgment", False),
    ("ORDER granting extension re 45 Motion for Summary Judgment", False),
    ("ORDER granting leave to file an amicus brief re 45 Motion for Summary Judgment", False),
    ("SCHEDULING ORDER. The Court will set deadlines after ruling on the parties' cross motions "
     "for summary judgment.", False),
])
def test_an_order_deciding_summary_judgment_keeps_its_protection(desc, expected):
    assert rf.order_like_text(desc) is expected


def test_a_bare_short_form_flags_unless_an_order_on_its_entry_number_reads_it():
    assert [r["key"] for r in tagged("bare_no_order_twin") if read(r) != "unreadable"] == []
    # A bare form takes its order twin's reading, flagged (the Sixth Circuit's 75925 and
    # 90567) or not (the Fourth Circuit's "Order filed" rows and D. Del.'s 93134). 91200's
    # twin 93265 opens "Corrected ORDER filed", an order since "corrected" joined the list.
    reads = tagged("bare_order_twin")
    taken = {"flag": 0, None: 0}
    for r in reads:
        sib = rf.twins(r["row"], [r["row"]] + r["context"])
        want = "flag" if any(rf.order_like_text(t["description"]) for t in sib) else None
        assert sib and rf.is_bare(r["row"]["description"]) and read(r) == want, r["key"]
        taken[want] += 1
    assert taken == {"flag": 2, None: 14}
    [r] = [r for r in reads if r["key"] == "held:91200"]
    [twin] = rf.twins(r["row"], [r["row"]] + r["context"])
    assert twin["id"] == 93265 and twin["description"].startswith("Corrected ORDER filed")
    # C.D. Cal.'s "Order": its one row on the entry number is a party's motion, no order.
    [r] = [r for r in D0 if r["key"] == "held:93942"]
    assert r["context"] and not rf.twins(r["row"], [r["row"]] + r["context"])


def test_the_modifier_list_is_closed():
    """A party's PROPOSED ORDER stays unheaded though it names a motion to dismiss, and so
    does a motion asking for an order, "MOTION" being a modifier only before the type."""
    [p] = tagged("proposed_order")
    [m] = tagged("motion_naming_an_order")
    for r in (p, m):
        assert not rf.HEAD.match(rf.norm(r["row"]["description"])) and read(r) is None
    assert rf.PROTECT.search(rf.norm(p["row"]["description"]))


def test_a_partys_proposed_order_stays_unflagged_corrected_or_not():
    """The D0's "Proposed Order re" skips, each a party's filing, and a "CORRECTED PROPOSED
    ORDER": "CORRECTED" joined the closed list as a court's own order's modifier (Corey,
    2026-12-17), and before this test only the cap on flagged skips pinned them."""
    recs = tagged("proposed_order_re")
    assert len(recs) == 12 and {r["outcome"] for r in recs} == {"skip"}
    for r in recs:
        n = rf.norm(r["row"]["description"])
        assert n.lower().startswith("proposed order re ") and not rf.HEAD.match(n), r["key"]
        assert read(r) is None, r["key"]
    for desc in ("CORRECTED PROPOSED ORDER",
                 "CORRECTED PROPOSED ORDER re 63 MOTION to Dismiss/General filed by Minnesota, "
                 "State of, Steve Simon.",
                 "Corrected Proposed Order re 126 Motion for Leave to File, by NAACP Pennsylvania "
                 "State Conference"):
        row = {"id": 1, "case_id": "1", "entry_at": "2026-12-01", "description": desc,
               "document_url": None}
        order = {"id": 2, "case_id": "1", "entry_at": "2026-12-01", "document_url": None,
                 "description": "ORDER granting 63 Motion to Dismiss. The case is dismissed."}
        assert not rf.HEAD.match(rf.norm(desc)) and rf.order_like_text(desc) is False, desc
        assert rf.classify(row, [row, order]) is None, desc


@pytest.mark.parametrize("desc, expected", [
    ("[PROPOSED] ORDER GRANTING MOTION TO INTERVENE", False),
    ("CORRECTED ORDER granting the motion for a preliminary injunction", True),
    ("MOTION by United States of America for Entry of Judgment", False),
    ("MOTION ORDER, granting motion to amend caption", True),      # the Second Circuit's own
    ("SUMMARY ORDER affirming the judgment of the district court", True),
    ("FILED ORDER (Clerk): the appeal is dismissed for failure to prosecute", True),
    ("TEMPORARY RESTRAINING ORDER enjoining the enforcement of the rule", True),
    ("AMENDED NOTICE OF APPEAL as to 44 Order on Motion to Dismiss", True),
    ("JOINT STIPULATION of Dismissal with prejudice", True),
    ("MOTION for Voluntary Dismissal by United States", False),
    # the Eighth Circuit's head is no judge's name for the D. Mass. prefix to strip
    ("JUDGE ORDER: The district court's preliminary injunction is vacated.", True),
    ("Judge Indira Talwani: ELECTRONIC ORDER entered granting preliminary injunction", True),
])
def test_planted_forms(desc, expected):
    assert rf.order_like_text(desc) is expected


@pytest.mark.parametrize("desc", ["Order", "Oral Order", "Clerk's Order", "Paperless Order",
                                  "Electronic Order", "Judgment", "Order entered", "SO ORDERED",
                                  "Endorsed Order - not on motion"])
def test_a_head_only_short_form_is_bare_and_no_same_day_order_reads_it(desc):
    rows = [{"id": 1, "case_id": "1", "entry_at": "2026-12-01", "description": desc,
             "document_url": None},
            {"id": 2, "case_id": "1", "entry_at": "2026-12-01", "document_url": None,
             "description": "ORAL ORDER: The Motion for Admission Pro Hac Vice of Jane Doe (D.I. "
                            "65) is GRANTED for the defendant."}]
    assert rf.is_bare(desc) and rf.twins(rows[0], rows) == []
    assert rf.classify(rows[0], rows) == "unreadable"


# --- the two periods (Corey, 2026-12-12, ruling 3, and 2026-12-16) ---------------------------

def test_the_widened_period_runs_44_days_from_its_landing():
    start, end = dt.date.fromisoformat(rf.PERIOD_START), dt.date.fromisoformat(rf.PERIOD_END)
    assert (end - start).days == rf.PERIOD_DAYS == 44


def test_the_periods_split_at_the_landing_id():
    at = rf.PERIOD_START_ID
    gates = [{"record_read": [{"verdicts": {at: "noise", at + 1: "operative", at + 2: "duplicate",
                                            at + 3: "operative"},
                               "counts_once": {at + 3: at + 1}}]}]
    seed = {"case_id": "555", "gate_coverage": {"unlisted": "no-claim-order",
                                                "read_through": "2026-11-20", "ruled": "test",
                                                "verdicts": {at - 5: "noise", at + 9: "missed"}}}
    current, closed = rf.periods(gates, [seed])
    assert current == collections.Counter({"operative": 1, "duplicate": 1, "missed": 1,
                                           rf.COUNTED_ONCE: 1})
    assert closed == collections.Counter(noise=2)
    assert rf.tally(gates, [seed]) == current + closed


def test_the_closed_reading_prints_as_a_fixed_line_and_a_change_is_named():
    lines = rf.report_lines([], collections.Counter(), collections.Counter(rf.OLD_TEST_FINAL))
    assert "the widened test's period" in lines[1] and rf.PERIOD_END in lines[1]
    assert "V4's final reading" in lines[2]
    assert "15 distinct verdicts (7 operative, 8 noise, 0 missed)" in lines[2]
    assert "inconclusive, below 30 distinct" in lines[2]
    assert not any("MOVED" in ln for ln in lines)
    moved = collections.Counter(rf.OLD_TEST_FINAL)
    moved["missed"] += 1
    lines = rf.report_lines([], collections.Counter(), moved)
    assert "15 distinct verdicts (7 operative, 8 noise, 0 missed)" in lines[2]   # it stands
    assert any("THE CLOSED PERIOD'S VERDICTS MOVED" in ln and "missed 1 (closed at 0)" in ln
               for ln in lines)


def test_a_closed_verdict_changed_at_level_totals_is_named_too():
    at = rf.PERIOD_START_ID
    gates = [{"record_read": [{"verdicts": {at - 2: "operative", at - 1: "noise"}}]}]
    swapped = [{"record_read": [{"verdicts": {at - 2: "noise", at - 1: "operative"}}]}]
    assert rf.periods(gates)[1] == rf.periods(swapped)[1]
    assert rf.closed_digest(gates) != rf.closed_digest(swapped)
    assert rf.closed_digest(gates) == rf.closed_digest(copy.deepcopy(gates))
    totals = collections.Counter(rf.OLD_TEST_FINAL)
    assert not any("MOVED" in ln for ln in rf.report_lines([], collections.Counter(), totals,
                                                           rf.OLD_TEST_DIGEST))
    lines = rf.report_lines([], collections.Counter(), totals, rf.closed_digest(swapped))
    assert any("THE CLOSED PERIOD'S VERDICTS MOVED" in ln and "a verdict or a pair changed" in ln
               for ln in lines)
    # a verdict above the boundary is the widened period's and leaves the digest alone
    later = [{"record_read": [{"verdicts": {at - 2: "operative", at - 1: "noise",
                                            at + 1: "operative"}}]}]
    assert rf.closed_digest(later) == rf.closed_digest(gates)
