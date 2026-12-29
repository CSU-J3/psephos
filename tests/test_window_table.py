"""The push-window table's durations are arithmetic, and arithmetic is checked here.

A typed window of 3h25m27s was reported as 25m27s on 2026-09-15, the hours dropped across
midnight UTC, and the recount that every session ran checked categories only, so it
could not have seen it. See tools/window_table.py. This runs the tool against the live
docs/status.md on every CI push and pins its failure modes on synthetic rows.
"""
from __future__ import annotations

from pathlib import Path

from tools import window_table as wt

REPO = Path(__file__).resolve().parent.parent

HEAD = "  | push | pushed (Z) | window opened by | window | landed inside | rebase |\n  | --- | --- | --- | --- | --- | --- |\n"


def _rows(*lines: str):
    return wt.parse(HEAD + "\n".join(lines) + "\n")


def test_live_table_parses_and_every_duration_matches_its_endpoints():
    text = (REPO / "docs" / "status.md").read_text(encoding="utf-8")
    rows = wt.parse(text)
    assert rows, "the row pattern matched nothing; an empty table is not a pass"
    slots = wt.parse_slots(text)
    assert slots, "the slot pattern matched nothing; an empty slot table is not a pass"
    problems, counts = wt.check(rows, slots)
    assert problems == [], "\n".join(problems)
    assert counts["agree"] == counts["rows"]
    assert all(q["outcome"] is not None for q in counts["qualifying"])


def test_hours_dropped_across_midnight_fires():
    rows = _rows(
        "  | `aaaaaaa` | 09-14 20:59:39 | fresh clone at `bbbbbbb` (clone gone, not recoverable), 20:50:00 | **9m39s** | — | no |",
        "  | `ccccccc` | 09-15 00:25:06 | prev push | **25m27s** | — | no |",
    )
    problems, _ = wt.check(rows)
    assert len(problems) == 1 and "3h25m27s" in problems[0]


def test_open_time_after_push_time_is_the_previous_day():
    rows = _rows("  | `aaaaaaa` | 09-15 00:05:00 | fresh clone at `bbbbbbb` (clone gone, not recoverable), 23:55:00 | **10m00s** | — | no |")
    assert wt.check(rows)[0] == []


def test_stale_open_runs_from_the_previous_row():
    rows = _rows(
        "  | `aaaaaaa` | 09-08 18:38:14 | fresh clone at `bbbbbbb` (clone gone, not recoverable), 18:30:00 | **8m14s** | — | no |",
        "  | `ccccccc` | 09-09 17:43:28 | STALE OPEN — prior session's last push | **23h05m14s** | `ddddddd` | **YES** |",
    )
    assert wt.check(rows)[0] == []


def test_an_open_with_no_written_start_fails():
    rows = _rows("  | `aaaaaaa` | 09-08 00:24:30 | fetch + FF onto `bbbbbbb` | **0m57s** | — | no |")
    problems, _ = wt.check(rows)
    assert len(problems) == 1 and "not derivable" in problems[0]


def test_one_second_is_tolerated_two_are_not():
    base = "  | `aaaaaaa` | 09-08 00:00:00 | fresh clone at `bbbbbbb` (clone gone, not recoverable), 23:50:00 | **{}** | — | no |"
    assert wt.check(_rows(base.format("10m01s")))[0] == []
    assert len(wt.check(_rows(base.format("10m02s")))[0]) == 1


SLOTS_HEAD = "  | slot (Z) | run | data commit | landed (Z) |\n  | --- | --- | --- | --- |\n"


def _slots(*lines: str):
    return wt.parse_slots(SLOTS_HEAD + "\n".join(lines) + "\n")


# Window 09-10 17:00:00 -> 20:13:18 meets only the 12:17 slot's landing range, and
# 09-10 20:20:00 -> 09-11 00:00:00 only the 18:17 slot's, under docs/bands.yaml as it
# stood on 2026-09-15 (landing 2h11m48s to 6h02m14s, or 2h11m24s near once P2 closed).
QUAL = (
    "  | `4abdd83` | 09-10 20:13:18 | fresh clone at `bbbbbbb` (clone gone, not recoverable), 17:00:00 | **3h13m18s** | — | no |",
    "  | `ccccccc` | 09-10 20:20:00 | prev push | **6m42s** | — | no |",
    "  | `ddddddd` | 09-11 00:00:00 | prev push | **3h40m00s** | `eeeeeee` | **YES** |",
)


def test_prediction_band_is_read_off_the_recomputed_window():
    slots = _slots(
        "  | 09-10 12:17 | `1` | `aaaaaaa` | 09-10 16:35:29 |",
        "  | 09-10 18:17 | `2` | `bbbbbbb` | 09-10 21:03:53 |",
    )
    problems, counts = wt.check(_rows(*QUAL), slots)
    assert problems == []
    got = [(q["sha"], q["rebased"], q["outcome"]) for q in counts["qualifying"]]
    assert got == [("4abdd83", False, "missed"), ("ddddddd", True, "caught")]
    assert counts["outcomes"] == {"caught": 1, "missed": 1, "none": 0}
    assert counts["qualifying"][0]["into_band"] == "13m18s"


# Two qualifying windows of DIFFERENT SHAPES, so the split has something to split.
# `0000000` only exists to give `4abdd83` a previous push to open from.
KINDS = (
    "  | `0000000` | 09-10 17:00:00 | fresh clone at `zzzzzzz` (clone gone, not recoverable), 16:50:00 | **10m00s** | — | no |",
    "  | `4abdd83` | 09-10 20:13:18 | prev push | **3h13m18s** | — | no |",
    "  | `ddddddd` | 09-11 00:00:00 | STALE OPEN — prior session's last push | **3h46m42s** | `eeeeeee` | **YES** |",
)

KIND_SLOTS = (
    "  | 09-10 12:17 | `1` | `aaaaaaa` | 09-10 16:35:29 |",
    "  | 09-10 18:17 | `2` | `bbbbbbb` | 09-10 21:03:53 |",
)


def test_window_kind_names_all_four_shapes():
    rows = _rows(
        "  | `0000000` | 09-10 17:00:00 | fresh clone at `zzzzzzz` (clone gone, not recoverable), 16:50:00 | **10m00s** | — | no |",
        "  | `1111111` | 09-10 17:10:00 | prev push | **10m00s** | — | no |",
        "  | `2222222` | 09-10 17:20:00 | fetch + FF onto `yyyyyyy` (branch reflog), 17:15:00 | **5m00s** | — | no |",
        "  | `3333333` | 09-10 20:00:00 | STALE OPEN — prior session's last push | **2h40m00s** | — | no |",
    )
    assert [r.kind for r in rows] == ["fresh clone", "prev push", "fetch", "stale open"]


def test_the_tally_is_split_by_window_kind():
    # The totals say one catch in two. They cannot say that the catch was a stale
    # open, which is the whole question: every stale open in the live table before
    # `e4f6ea6` ran 15h55m to 23h05m and rebased, so a shape that rebases whenever
    # it appears would be carrying the prediction if the split lived only in prose.
    problems, counts = wt.check(_rows(*KINDS), _slots(*KIND_SLOTS))
    assert problems == []
    assert counts["outcomes"] == {"caught": 1, "missed": 1, "none": 0}
    assert counts["outcomes_by_kind"] == {
        "prev push": {"caught": 0, "missed": 1, "none": 0},
        "stale open": {"caught": 1, "missed": 0, "none": 0},
    }


def test_the_landing_position_is_reported_and_is_not_the_band_position():
    # Two different questions about one sample. `ddddddd` sits 46m42s into the 3h
    # band (25.9%) while its landing falls 50m35s into its own 3h46m42s window
    # (22.3%). The live case is sharper: e4f6ea6's landing fell 4.9% in, so the
    # window barely had to be open to catch it.
    problems, counts = wt.check(_rows(*KINDS), _slots(*KIND_SLOTS))
    assert problems == []
    caught = counts["qualifying"][-1]
    assert caught["outcome"] == "caught"
    assert caught["landing_into"] == "50m35s"
    assert round(caught["landing_pct"], 1) == 22.3
    assert round(caught["band_pct"], 1) == 25.9
    # a sample that caught nothing reports no position rather than a zero
    missed = counts["qualifying"][0]
    assert missed["outcome"] == "missed"
    assert missed["landing_at"] is None and missed["landing_pct"] is None


def test_slot_with_no_run_is_no_opportunity_not_a_miss():
    rows = _rows(QUAL[0])
    problems, counts = wt.check(rows, _slots("  | 09-10 12:17 | — | — | no run |"))
    assert problems == [] and counts["qualifying"][0]["outcome"] == "none"
    problems, counts = wt.check(rows, _slots("  | 09-10 12:17 | `1` | — | no commit |"))
    assert problems == [] and counts["qualifying"][0]["outcome"] == "none"


def test_qualifying_window_without_a_slot_row_refuses():
    problems, counts = wt.check(_rows(QUAL[0]), {})
    assert len(problems) == 1 and "cannot classify" in problems[0]
    assert counts["qualifying"][0]["outcome"] is None


BANDS_YAML = """
fire:
  near: {{value: {fn}, n: 1, set_by: x, moved: 2026-01-01, bound: upper}}
  far: {{value: {ff}, n: 1, set_by: x, moved: 2026-01-01, bound: lower}}
commit_lag:
  near: {{value: {cn}, n: 1, set_by: x, moved: 2026-01-01, bound: upper}}
  far: {{value: {cf}, n: 1, set_by: x, moved: 2026-01-01, bound: lower}}
wall_clock:
  near: {{value: {wn}, n: 1, set_by: x, moved: 2026-01-01, bound: upper}}
  far: {{value: {wf}, n: 1, set_by: x, moved: 2026-01-01, bound: unsigned}}
finish_gap:
  far: {{value: {gf}, n: 1, set_by: x, moved: 2026-01-01, bound: lower}}
frozen_tally:
  fire: {{near: 2h05m29s, far: 5h37m52s}}
  commit_lag: {{near: 5m38s, far: 24m22s}}
"""


def _bands(tmp_path, fn="2h00m00s", ff="5h00m00s", cn="5m00s", cf="20m00s",
           wn="5m00s", wf="30m00s", gf="11h00m00s"):
    p = tmp_path / "bands.yaml"
    p.write_text(BANDS_YAML.format(fn=fn, ff=ff, cn=cn, cf=cf, wn=wn, wf=wf, gf=gf), encoding="utf-8")
    return wt.load_bands(p)


def test_landing_range_is_derived_from_the_declared_bands():
    # The live constants: derived, not typed.
    assert wt.LAND_NEAR == wt.FIRE_NEAR + wt.COMMIT_LAG_MIN
    assert wt.LAND_FAR == wt.FIRE_FAR + wt.COMMIT_LAG_MAX
    assert wt.LANDING == wt.load_bands().landing


def test_moving_a_declared_edge_moves_the_landing_range(tmp_path):
    base = _bands(tmp_path)
    assert wt._fmt(base.landing[0]) == "2h05m00s" and wt._fmt(base.landing[1]) == "5h20m00s"
    moved = _bands(tmp_path, cn="4m30s")
    assert wt._fmt(moved.landing[0]) == "2h04m30s"
    assert moved.landing[1] == base.landing[1]


def test_the_stall_edge_is_declared_and_read_off_the_file():
    # finish_gap.far is measured on the runs table and declared, never summed from the
    # edges (Corey, 2026-12-26).
    b = wt.load_bands()
    assert wt._fmt(b.finish_gap_far) == "11h08m39s"
    assert b.bounds["finish_gap.far"] == "lower"


def test_moving_the_stall_edge_moves_neither_landing_nor_the_thresholds(tmp_path):
    base = _bands(tmp_path)
    moved = _bands(tmp_path, gf="13h44m20s")
    assert wt._fmt(moved.finish_gap_far) == "13h44m20s"
    assert moved.landing == base.landing
    assert wt.thresholds(moved) == wt.thresholds(base)


def test_a_bands_file_without_the_stall_edge_is_refused(tmp_path):
    p = tmp_path / "bands.yaml"
    text = BANDS_YAML.format(fn="2h00m00s", ff="5h00m00s", cn="5m00s", cf="20m00s",
                             wn="5m00s", wf="30m00s", gf="11h00m00s")
    p.write_text(text.split("finish_gap:")[0], encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="finish_gap.far"):
        wt.load_bands(p)


def test_the_tally_classifies_on_the_frozen_edges_whatever_the_live_ones_read(tmp_path):
    # The prediction tally was classified at a95da6c on that day's landing range, and the
    # edges moved on 2026-12-26 must not reclassify it (Corey, 2026-12-26). check()
    # defaults to the frozen range; the live landing range is a separate figure.
    import inspect
    b = wt.load_bands()
    assert (wt._fmt(b.frozen_landing[0]), wt._fmt(b.frozen_landing[1])) == ("2h11m07s", "6h02m14s")
    assert wt.FROZEN_LANDING == b.frozen_landing
    assert inspect.signature(wt.check).parameters["landing"].default == wt.FROZEN_LANDING
    base, moved = _bands(tmp_path), _bands(tmp_path, ff="22h33m39s", cn="4m11s")
    assert moved.frozen_landing == base.frozen_landing
    assert moved.landing != base.landing


def test_a_bands_file_without_the_frozen_tally_is_refused(tmp_path):
    p = tmp_path / "bands.yaml"
    text = BANDS_YAML.format(fn="2h00m00s", ff="5h00m00s", cn="5m00s", cf="20m00s",
                             wn="5m00s", wf="30m00s", gf="11h00m00s")
    p.write_text(text.split("frozen_tally:")[0], encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="frozen_tally"):
        wt.load_bands(p)


def _ret(bands, **over):
    """The live retirement block, overridable. `check_retirement` is pure, so every
    clause below is exercised without Turso, `gh` or a clock."""
    import dataclasses
    base = {"min_samples": 20, "trail_bound": "1m00s"}
    return dataclasses.replace(bands, retirement={**base, **over})


def _samples(n, seconds=3.0):
    from datetime import timedelta
    return [{"run_id": str(i), "trail": timedelta(seconds=seconds)} for i in range(n)]


def test_the_retirement_condition_is_read_from_the_file_not_typed_here():
    # The live file carries it, and the two numbers the condition turns on come off
    # that file rather than out of this module.
    b = wt.load_bands()
    assert b.retirement["min_samples"] == 20
    assert b.retirement["trail_bound"] == "1m00s"
    assert b.retirement["restamp_mark"] == "24h00m00s"
    # The condition read MET and a person re-signed the edge by hand (Corey, 2026-12-26).
    # The tool reads the block and never writes `bound`.
    assert b.bounds["wall_clock.far"] == "lower"


def test_a_trail_past_the_restamp_mark_leaves_the_samples():
    # GitHub's sweep moved updatedAt on runs months old, which reads as a trail of months.
    # Past the mark a sample leaves, counted apart, and the rest still meet the condition.
    from datetime import timedelta
    swept = [{"run_id": "swept", "trail": timedelta(days=90, seconds=12)}]
    v = wt.check_retirement(_ret(wt.load_bands(), restamp_mark="24h00m00s"), _samples(20) + swept)
    assert (v["n"], [x["run_id"] for x in v["restamped"]], v["met"]) == (20, ["swept"], True)
    assert not v["over"]


def test_a_trail_of_the_restamp_mark_or_less_stays_and_fails():
    # Between trail_bound and the mark a sample stays in, and it fails the condition.
    from datetime import timedelta
    late = [{"run_id": "late", "trail": timedelta(hours=24)}]
    v = wt.check_retirement(_ret(wt.load_bands(), restamp_mark="24h00m00s"), _samples(20) + late)
    assert (v["n"], v["restamped"], v["met"]) == (21, [], False)
    assert [x["run_id"] for x in v["over"]] == ["late"]


def test_a_block_without_the_mark_leaves_nothing_out():
    from datetime import timedelta
    swept = [{"run_id": "swept", "trail": timedelta(days=90)}]
    v = wt.check_retirement(_ret(wt.load_bands()), _samples(20) + swept)
    assert (v["n"], v["restamped"], v["met"]) == (21, [], False)


def test_main_classifies_the_tally_on_the_frozen_range(monkeypatch, capsys):
    # main() hands check() the frozen range explicitly. On the live edges the tally's three
    # windows read UNCLASSIFIED and the run exits 1. The join is stubbed: no Turso, no gh.
    monkeypatch.setattr(wt, "trail_samples", lambda limit=100: ([], "stubbed"))
    assert wt.main([]) == 0
    out = capsys.readouterr().out
    assert "prediction tally's landing (derived from frozen_tally, the edges at a95da6c) 2h11m07s to 6h02m14s" in out
    assert "UNCLASSIFIED" not in out


def test_main_says_whether_the_signed_edge_still_meets_its_condition(monkeypatch, capsys):
    from datetime import timedelta
    monkeypatch.setattr(wt, "trail_samples", lambda limit=100: (_samples(20), None))
    wt.main([])
    assert "-- MET, signed lower" in capsys.readouterr().out
    bad = _samples(20) + [{"run_id": "neg", "trail": timedelta(seconds=-1)}]
    monkeypatch.setattr(wt, "trail_samples", lambda limit=100: (bad, None))
    wt.main([])
    out = capsys.readouterr().out
    assert "1 NEGATIVE" in out and "-- NOT MET while signed lower" in out


def test_too_few_samples_is_not_yet_rather_than_a_failure():
    v = wt.check_retirement(_ret(wt.load_bands()), _samples(19))
    assert (v["n"], v["need"], v["met"]) == (19, 20, False)
    assert not v["negative"] and not v["over"]


def test_the_condition_is_met_at_the_declared_count():
    v = wt.check_retirement(_ret(wt.load_bands()), _samples(20))
    assert v["met"] is True


def test_one_negative_trail_voids_the_condition_however_large_n_is():
    # THE CLAUSE THAT IS A REFUSAL AND NOT A TOLERANCE. updatedAt before finished_at
    # falsifies the premise that updatedAt sits at or after completion, so the argument
    # for signing collapses rather than narrows -- 500 good samples do not outvote it.
    from datetime import timedelta
    bad = _samples(500) + [{"run_id": "x", "trail": timedelta(seconds=-0.001)}]
    v = wt.check_retirement(_ret(wt.load_bands()), bad)
    assert v["met"] is False and len(v["negative"]) == 1


def test_a_trail_over_the_bound_voids_it_and_is_reported_separately():
    # Distinct from the negative case: this one says the lag MOVED, which is a real
    # reading about GitHub rather than a refuted premise, so it counts in its own field.
    from datetime import timedelta
    over = _samples(20) + [{"run_id": "x", "trail": timedelta(seconds=61)}]
    v = wt.check_retirement(_ret(wt.load_bands()), over)
    assert v["met"] is False and len(v["over"]) == 1 and not v["negative"]
    # 60s exactly is inside the bound; the clause is "within", not "under".
    edge = _samples(20) + [{"run_id": "x", "trail": timedelta(seconds=60)}]
    assert wt.check_retirement(_ret(wt.load_bands()), edge)["met"] is True


def test_moving_the_declared_bound_moves_the_verdict_with_no_edit_here():
    # The mutation that proves the number is read rather than baked in.
    from datetime import timedelta
    s = _samples(20) + [{"run_id": "x", "trail": timedelta(seconds=61)}]
    assert wt.check_retirement(_ret(wt.load_bands()), s)["met"] is False
    assert wt.check_retirement(_ret(wt.load_bands(), trail_bound="2m00s"), s)["met"] is True


def test_an_empty_sample_list_is_never_met():
    # Guards the degenerate read: `runs` empty, or no row inside the run list's window,
    # must not present as a satisfied condition on a min_samples of 0.
    assert wt.check_retirement(_ret(wt.load_bands(), min_samples=0), [])["met"] is False


def test_the_trail_formatter_keeps_sub_second_precision():
    # _fmt TRUNCATES to whole seconds, and on a seconds-scale quantity that is most of
    # the figure: the first three trails render 0m03s/0m02s/0m02s through it, a range
    # understating both ends of a true 2.811s-3.607s.
    from datetime import timedelta
    assert wt._fmt_trail(timedelta(seconds=3.60744)) == "3.607s"
    assert wt._fmt(timedelta(seconds=3.60744)) == "0m03s"
    assert wt._fmt_trail(None) == "-"


def test_an_edge_without_provenance_is_refused(tmp_path):
    p = tmp_path / "bands.yaml"
    p.write_text(BANDS_YAML.format(fn="2h00m00s", ff="5h00m00s", cn="5m00s", cf="20m00s",
                                   wn="5m00s", wf="30m00s", gf="11h00m00s")
                 .replace(", set_by: x", "", 1), encoding="utf-8")
    import pytest
    with pytest.raises(ValueError, match="set_by"):
        wt.load_bands(p)


def test_a_landing_between_the_two_near_edges_splits_the_ranges():
    # A commit recorded between the fire near edge and the landing near edge, placed off
    # the DECLARED near edges so this test survives an edge moving. Each far edge is its
    # near edge plus an hour, so no other slot's range reaches the window: the live far
    # edges (fire.far 22h33m39s since 2026-12-26) reach slots this table lacks. Read as a
    # fire range, the old behaviour, the slot meets the window and the commit is caught.
    # Read as a landing range, the slot cannot have landed yet: no opportunity.
    import inspect
    from datetime import datetime, timedelta, timezone
    z = timezone.utc
    hour = timedelta(hours=1)
    fire, landing = (wt.FIRE_NEAR, wt.FIRE_NEAR + hour), (wt.LAND_NEAR, wt.LAND_NEAR + hour)
    slot = datetime(2026, 9, 10, 12, 17, tzinfo=z)
    between = slot + wt.FIRE_NEAR + (wt.LAND_NEAR - wt.FIRE_NEAR) / 2
    between = between.replace(microsecond=0)
    start, end = slot + (wt.FIRE_NEAR / 2), between + (wt.LAND_NEAR - wt.FIRE_NEAR) / 4
    assert slot + wt.FIRE_NEAR < between < end < slot + wt.LAND_NEAR
    slots = _slots(f"  | 09-10 12:17 | `1` | `aaaaaaa` | {between:%m-%d %H:%M:%S} |")
    # classify's third value is WHERE the catch landed -- `between` under the fire
    # range, and nothing at all under the landing range, where there is no catch.
    assert wt.classify(start, end, slots, fire) == ("caught", [], between)
    assert wt.classify(start, end, slots, landing) == ("none", [], None)
    assert inspect.signature(wt.classify).parameters["rng"].default == wt.LANDING, \
        "classification must default to the landing range"


def test_caught_must_agree_with_rebase():
    # a landing inside the window on a row that says no rebase
    problems, _ = wt.check(_rows(QUAL[0]), _slots("  | 09-10 12:17 | `1` | `aaaaaaa` | 09-10 17:10:00 |"))
    assert len(problems) == 1 and "classified caught but rebase no" in problems[0]


def test_an_open_time_must_name_the_instrument_that_produced_it():
    # Two reflogs answer "when did the fetch land" and disagree by tens of seconds --
    # 11m54s on `bdf4a6c`. The tool cannot tell them apart (a reflog is clone-local), so
    # what it enforces is that the row SAYS which one, and an untagged time is a failure
    # rather than a figure a later reader has to guess the provenance of.
    untagged = "  | `aaaaaaa` | 09-15 00:05:00 | fresh clone at `bbbbbbb`, 23:55:00 | **10m00s** | — | no |"
    problems, _ = wt.check(_rows(untagged))
    assert len(problems) == 1 and "names no instrument" in problems[0]

    tagged = untagged.replace("`bbbbbbb`,", "`bbbbbbb` (clone gone, not recoverable),")
    assert wt.check(_rows(tagged))[0] == []


# --- the concurrency thresholds, and the signing rule --------------------------------


def _fmt(td):
    return wt._fmt(td)


def test_thresholds_are_computed_at_the_declared_edges():
    # Four ranges, nothing between them: the two fire edges against the two wall-clock
    # extremes. These are the file's own numbers, so a moved edge moves this test -- which
    # is the point: the figures are DERIVED, and nothing may type them anywhere else.
    b = wt.load_bands()
    got = {(t["threshold"], t["edge"]): (_fmt(t["low"]), _fmt(t["high"])) for t in wt.thresholds(b)}
    assert got[("pending", "near")] == ("7h33m02s", "8h01m11s")
    assert got[("pending", "far")] == ("28h01m12s", "28h29m21s")
    assert got[("cancellation", "near")] == ("13h33m02s", "14h01m11s")
    assert got[("cancellation", "far")] == ("34h01m12s", "34h29m21s")
    # and each is the period plus the lag less the wall clock, not a typed constant
    assert got[("cancellation", "far")][1] == _fmt(
        wt.CANCEL_PERIOD + b.fire_far - b.wall_near
    )


def test_the_near_low_end_and_the_far_high_end_are_signed():
    signs = {(t["threshold"], t["edge"]): (t["low_sign"], t["high_sign"])
             for t in wt.thresholds(wt.load_bands())}
    # Since wall_clock.far's re-sign (2026-12-26) a low end subtracts a lower bound, which
    # reads high: the near row's fire edge reads high too and signs, the far row's reads
    # low and doesn't. A high end subtracts wall_clock.near's upper bound, which reads low:
    # only the far row's fire edge agrees.
    assert signs[("pending", "near")] == ("high", None)
    assert signs[("pending", "far")] == (None, "low")
    assert signs[("cancellation", "near")] == ("high", None)
    assert signs[("cancellation", "far")] == (None, "low")


def test_the_unsigned_counterfactual_signs_two_fewer_figures():
    # Computed, not asserted: put wall_clock.far back to `unsigned`, the file as it stood
    # until 2026-12-26. The near-row low end loses its sign on each threshold, and nothing
    # else moves.
    b = wt.load_bands()
    bounds = dict(b.bounds, **{"wall_clock.far": "unsigned"})
    signs = {(t["threshold"], t["edge"]): (t["low_sign"], t["high_sign"])
             for t in wt.thresholds(b, bounds)}
    assert signs[("pending", "near")] == (None, None)
    assert signs[("pending", "far")] == (None, "low")
    declared = sum(1 for t in wt.thresholds(b) for k in ("low_sign", "high_sign") if t[k])
    counter = sum(1 for t in wt.thresholds(b, bounds) for k in ("low_sign", "high_sign") if t[k])
    assert counter == declared - 2, "one figure fewer signed on each of the two thresholds"


def test_flipping_a_declared_direction_moves_the_signs_as_the_rule_predicts():
    # THE MUTATION TEST, run from a baseline the two tests above assert green. Each flip
    # is one edge's declared direction; the expected pair is worked from the rule -- a
    # positive term carries its direction through, the subtracted term flips it -- and
    # not from the implementation.
    b = wt.load_bands()

    def signs(**over):
        bounds = dict(b.bounds, **over)
        return {(t["threshold"], t["edge"]): (t["low_sign"], t["high_sign"])
                for t in wt.thresholds(b, bounds)}

    # fire.near becomes a lower bound: the near-row low end loses its sign, and the high
    # end now has both inputs low.
    assert signs(**{"fire.near": "lower"})[("pending", "near")] == (None, "low")
    # fire.far becomes an upper bound: the far-row low end signs high and the high end
    # loses its sign.
    assert signs(**{"fire.far": "upper"})[("pending", "far")] == ("high", None)
    # wall_clock.near becomes a lower bound: subtracting an understatement reads high,
    # so the near-row high end signs high and the far-row high end loses its sign.
    flipped = signs(**{"wall_clock.near": "lower"})
    assert flipped[("pending", "near")] == ("high", "high")
    assert flipped[("pending", "far")] == (None, None)
    # wall_clock.far becomes an upper bound: the far-row low end signs low and the
    # near-row low end loses its sign.
    flipped = signs(**{"wall_clock.far": "upper"})
    assert flipped[("pending", "far")] == ("low", "low")
    assert flipped[("pending", "near")] == (None, None)


def test_a_missing_or_bad_bound_is_a_refusal(tmp_path):
    # The directions are DECLARED. A file without them cannot be signed, and the loader
    # says so rather than defaulting to a direction nobody wrote down.
    src = (REPO / "docs" / "bands.yaml").read_text(encoding="utf-8")
    # the FIELD on wall_clock.far, the one line that carries its re-sign note
    kept = [ln for ln in src.splitlines(True) if not ln.startswith("    bound: lower   # re-signed")]
    assert len(kept) == len(src.splitlines(True)) - 1
    broken = tmp_path / "bands.yaml"
    broken.write_text("".join(kept), encoding="utf-8")
    try:
        wt.load_bands(broken)
    except ValueError as e:
        assert "bound" in str(e)
    else:
        raise AssertionError("a missing `bound` must refuse")
