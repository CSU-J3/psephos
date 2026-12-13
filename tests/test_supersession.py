"""Suite for the supersession backfill (scripts/backfill_supersession.py).

Offline and deterministic: temp SQLite DB, no network, never touches Turso. main() is
NOT exercised (it calls config.load_env()/db.connect(), which route to production Turso
when the env is set). Tests drive the conn-parameterized run()/verify()/apply_links()
against a temp DB, so the suite can never write to the remote.

The refusal cases matter more than the happy path: a partial mapping is worse than none.

Run:  pytest tests/test_supersession.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
os.chdir(REPO)

import db  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "backfill_supersession", os.path.join(REPO, "scripts", "backfill_supersession.py"))
backfill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backfill)

# Two valid pairs, shaped like the real ones (district terminated -> circuit live).
PAIRS = [
    ("100", "1:25-cv-01", "900", "26-1"),
    ("200", "2:25-cv-02", "901", "26-2"),
]


def _conn():
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    db.init_db(path)
    return db.connect(path)


def _case(conn, case_id, status, docket):
    conn.execute(
        "INSERT INTO cases (case_id, caption, status, docket_number) VALUES (?, ?, ?, ?)",
        (case_id, f"case {case_id}", status, docket),
    )
    conn.commit()


def _seed_valid(conn, pairs=PAIRS):
    for src_id, src_dock, tgt_id, tgt_dock in pairs:
        _case(conn, src_id, "terminated", src_dock)
        _case(conn, tgt_id, "pending", tgt_dock)


def _superseded(conn):
    return {r["case_id"]: r["superseded_by"]
            for r in conn.execute("SELECT case_id, superseded_by FROM cases").fetchall()}


# --- happy path -------------------------------------------------------------

def test_apply_writes_exactly_the_pairs():
    conn = _conn()
    _seed_valid(conn)
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    conn.commit()
    assert errs == [] and linked == 2
    s = _superseded(conn)
    assert s["100"] == "900" and s["200"] == "901"   # district rows point forward
    assert s["900"] is None and s["901"] is None       # circuit rows untouched
    conn.close()


def test_refile_pair_links_no_court_assumption():
    """A refile links exactly like a circuit appeal: source and target are BOTH district
    courts with district-format dockets. Proves the guards carry no court assumption --
    the claim the Georgia venue refile (handoff 14) rests on."""
    conn = _conn()
    refile = [("300", "5:25-cv-00548", "301", "1:26-cv-00485")]  # M.D. Ga. -> N.D. Ga. shape
    _case(conn, "300", "terminated", "5:25-cv-00548")
    _case(conn, "301", "pending", "1:26-cv-00485")
    errs, linked = backfill.run(conn, refile, apply=True)
    conn.commit()
    assert errs == [] and linked == 1
    assert _superseded(conn)["300"] == "301"
    assert _superseded(conn)["301"] is None   # successor untouched
    conn.close()


def test_dry_run_writes_nothing():
    conn = _conn()
    _seed_valid(conn)
    errs, linked = backfill.run(conn, PAIRS, apply=False)
    assert errs == [] and linked == 0
    assert all(v is None for v in _superseded(conn).values())
    conn.close()


# --- refusals (the point of the unit) ---------------------------------------

def test_missing_target_refuses_whole_run():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("DELETE FROM cases WHERE case_id = '901'")   # second pair's target gone
    conn.commit()
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    assert linked == 0 and any("901" in e and "missing" in e for e in errs)
    # refusal-first: the VALID first pair is NOT written either
    assert all(v is None for v in _superseded(conn).values())
    conn.close()


def test_non_terminated_source_refuses():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("UPDATE cases SET status = 'pending' WHERE case_id = '100'")
    conn.commit()
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    assert linked == 0 and any("100" in e and "terminated" in e for e in errs)
    assert all(v is None for v in _superseded(conn).values())
    conn.close()


def test_terminated_target_refuses():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '900'")
    conn.commit()
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    assert linked == 0 and any("900" in e and "terminated" in e for e in errs)
    assert all(v is None for v in _superseded(conn).values())
    conn.close()


# --- an applied pair is a record (Corey's order of 2026-12-11, the pairs' step 2) ---
# Its source already carries superseded_by = its target. verify() checks it on its two
# dockets and its source's status, and its target may terminate since. The committed
# PAIRS refused every run from 2026-10-02 on its own Georgia refile tuple, its target
# 72193752 terminated, until this rule.


def _apply_then_terminate_target(conn, target="900"):
    _seed_valid(conn)
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    conn.commit()
    assert errs == [] and linked == 2
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = ?", (target,))
    conn.commit()


def test_an_applied_pair_whose_target_later_terminated_passes():
    conn = _conn()
    _apply_then_terminate_target(conn)
    assert backfill.verify(conn, PAIRS) == []
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    conn.commit()
    assert errs == [] and linked == 2
    assert _superseded(conn)["100"] == "900" and _superseded(conn)["900"] is None
    lines = backfill.describe(conn, PAIRS)
    assert "applied" in _line(lines, "target", "900")
    assert not any("applied" in ln for ln in lines if ln.split()[:1] == ["source"])
    assert not any("!= a live docket" in ln for ln in lines)
    conn.close()


def _line(lines, role, case_id):
    return next(ln for ln in lines if ln.split()[:2] == [role, case_id])


def test_describe_with_a_missing_source_marks_the_terminated_target():
    """describe() reads the source row before its loop, to find an applied pair. A
    missing source is unapplied: the table prints ROW MISSING and the refusal mark, and
    verify() refuses on the missing row."""
    conn = _conn()
    _seed_valid(conn)
    conn.execute("DELETE FROM cases WHERE case_id = '100'")
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '900'")
    conn.commit()
    lines = backfill.describe(conn, PAIRS)
    assert "ROW MISSING" in _line(lines, "source", "100")
    tgt = _line(lines, "target", "900")
    assert "!= a live docket" in tgt and "applied" not in tgt
    assert backfill.verify(conn, PAIRS) == ["100: source row missing"]
    conn.close()


def test_a_source_in_two_pairs_refuses():
    """Georgia's collapse, the error the next tuple's comment names: the applied refile
    kept, and the appeal written from M.D. Ga. in place of N.D. Ga. Before the applied
    rule the refile's terminated target refused this; the source count refuses it now,
    in either order, beside the collapse pair's own refusal on a source linked elsewhere,
    and nothing is written."""
    refile = ("300", "5:25-cv-00548", "301", "1:26-cv-00485")
    collapse = ("300", "5:25-cv-00548", "302", "26-14057")
    for pairs in ([refile, collapse], [collapse, refile]):
        conn = _conn()
        _case(conn, "300", "terminated", "5:25-cv-00548")
        _case(conn, "301", "pending", "1:26-cv-00485")
        assert backfill.run(conn, [refile], apply=True) == ([], 1)
        conn.commit()
        conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '301'")
        _case(conn, "302", "pending", "26-14057")
        errs, linked = backfill.run(conn, pairs, apply=True)
        conn.commit()
        assert linked == 0
        assert errs == ["300: source in 2 pairs, and superseded_by holds one successor",
                        _ELSEWHERE.format(src="300", sb="301", tgt="302")]
        assert _superseded(conn)["300"] == "301"
        conn.close()


def test_a_source_in_two_unapplied_pairs_refuses():
    """The source count is the only guard on two pairs neither of which has applied:
    superseded_by is NULL and both targets are live, so --apply would write the first
    and overwrite it with the second, in list order."""
    a = ("300", "5:25-cv-00548", "301", "1:26-cv-00485")
    b = ("300", "5:25-cv-00548", "302", "26-14057")
    conn = _conn()
    _case(conn, "300", "terminated", "5:25-cv-00548")
    _case(conn, "301", "pending", "1:26-cv-00485")
    _case(conn, "302", "pending", "26-14057")
    errs, linked = backfill.run(conn, [a, b], apply=True)
    conn.commit()
    assert linked == 0
    assert errs == ["300: source in 2 pairs, and superseded_by holds one successor"]
    assert _superseded(conn)["300"] is None
    conn.close()


def test_the_committed_pairs_name_each_source_once():
    """The same refusal, read off the module's own PAIRS so ci catches it before a run."""
    sources = [p[0] for p in backfill.PAIRS]
    assert len(sources) == len(set(sources))


def test_a_chain_applies_through_an_applied_pairs_terminated_target():
    """Georgia's shape: M.D. Ga. -> N.D. Ga. applied, then N.D. Ga. terminated and
    appealed. The new hop makes 72193752 a source while the refile keeps it a target."""
    conn = _conn()
    refile = ("300", "5:25-cv-00548", "301", "1:26-cv-00485")
    appeal = ("301", "1:26-cv-00485", "302", "26-14057")
    _case(conn, "300", "terminated", "5:25-cv-00548")
    _case(conn, "301", "pending", "1:26-cv-00485")
    assert backfill.run(conn, [refile], apply=True) == ([], 1)
    conn.commit()
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '301'")
    _case(conn, "302", "pending", "26-14057")
    assert backfill.run(conn, [refile], apply=False) == ([], 0)
    errs, linked = backfill.run(conn, [refile, appeal], apply=True)
    conn.commit()
    assert errs == [] and linked == 2
    s = _superseded(conn)
    assert s["300"] == "301" and s["301"] == "302" and s["302"] is None
    conn.close()


def test_an_applied_pair_still_refuses_on_a_live_source():
    conn = _conn()
    _apply_then_terminate_target(conn)
    conn.execute("UPDATE cases SET status = 'pending' WHERE case_id = '100'")
    conn.commit()
    errs = backfill.verify(conn, PAIRS)
    assert errs == ["100: source status 'pending', expected 'terminated'"]
    conn.close()


def test_an_applied_pair_still_refuses_on_either_docket():
    for case_id, side in (("100", "source"), ("900", "target")):
        conn = _conn()
        _apply_then_terminate_target(conn)
        conn.execute("UPDATE cases SET docket_number = 'x' WHERE case_id = ?", (case_id,))
        conn.commit()
        errs, linked = backfill.run(conn, PAIRS, apply=True)
        assert linked == 0
        assert errs == [f"{case_id}: {side} docket 'x' != expected "
                        f"{'1:25-cv-01' if side == 'source' else '26-1'!r}"]
        conn.close()


_ELSEWHERE = ("{src}: source superseded_by '{sb}', expected NULL or '{tgt}'; a correction "
              "to a record takes an explicit unlink first, outside this script")


def test_a_source_pointing_elsewhere_is_unapplied_and_its_terminated_target_refuses():
    """Applied means superseded_by equals THIS pair's target. A source linked to another
    row (here the other pair's target, since superseded_by is a foreign key) refuses on
    that link and keeps the live-target guard beside it."""
    conn = _conn()
    _seed_valid(conn)
    conn.execute("UPDATE cases SET superseded_by = '901' WHERE case_id = '100'")
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '900'")
    conn.commit()
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    assert linked == 0
    assert errs == [_ELSEWHERE.format(src="100", sb="901", tgt="900"),
                    "900: target status is 'terminated', expected a live docket"]
    assert "!= a live docket" in "\n".join(backfill.describe(conn, PAIRS))
    assert _superseded(conn)["100"] == "901"
    conn.close()


def test_a_source_pointing_elsewhere_refuses_with_a_live_target():
    """Georgia's refile tuple edited in place to the appeal. The source already names
    the refile and the new target is live, so before this rule the pair counted as
    unapplied, passed, and --apply overwrote the record. A source whose superseded_by
    names a different target refuses whatever that target's status, and nothing is
    written: a correction to a record takes an explicit unlink first, outside this
    script (Corey, 2026-12-13)."""
    refile = ("300", "5:25-cv-00548", "301", "1:26-cv-00485")
    edited = ("300", "5:25-cv-00548", "302", "26-14057")
    conn = _conn()
    _case(conn, "300", "terminated", "5:25-cv-00548")
    _case(conn, "301", "pending", "1:26-cv-00485")
    assert backfill.run(conn, [refile], apply=True) == ([], 1)
    conn.commit()
    conn.execute("UPDATE cases SET status = 'terminated' WHERE case_id = '301'")
    _case(conn, "302", "pending", "26-14057")
    errs, linked = backfill.run(conn, [edited], apply=True)
    conn.commit()
    assert linked == 0
    assert errs == [_ELSEWHERE.format(src="300", sb="301", tgt="302")]
    assert _superseded(conn)["300"] == "301"
    conn.close()


def test_docket_mismatch_refuses():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("UPDATE cases SET docket_number = '26-999' WHERE case_id = '900'")
    conn.commit()
    errs, linked = backfill.run(conn, PAIRS, apply=True)
    assert linked == 0 and any("900" in e and "docket" in e for e in errs)
    assert all(v is None for v in _superseded(conn).values())
    conn.close()


# --- the dry-run display, which IS the review gate --------------------------
# describe() replaced a printout of the PAIRS constant (handoff 36). These assert it
# shows queried values rather than asserted ones -- the property that makes the gate a
# check instead of an echo. A regression here silently restores a dry-run that approves
# anything.


def test_describe_shows_the_queried_value_and_marks_the_disagreement():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("UPDATE cases SET docket_number = '26-999', court = 'Ninth Circuit' "
                 "WHERE case_id = '900'")
    conn.commit()
    out = "\n".join(backfill.describe(conn, PAIRS))
    assert "26-999" in out          # the QUERIED docket, which PAIRS does not contain
    assert "!= 26-1" in out         # and the disagreement is marked against the assertion
    assert "Ninth Circuit" in out   # court is in no tuple: proof the row was read, not echoed
    conn.close()


def test_describe_flags_a_missing_row_and_a_live_source():
    conn = _conn()
    _seed_valid(conn)
    conn.execute("DELETE FROM cases WHERE case_id = '901'")          # target gone
    conn.execute("UPDATE cases SET status = 'pending' WHERE case_id = '100'")  # source alive
    conn.commit()
    out = "\n".join(backfill.describe(conn, PAIRS))
    assert "901" in out and "ROW MISSING" in out
    assert "!= terminated" in out   # the guard verify() would refuse on, shown per field
    conn.close()


# --- idempotency ------------------------------------------------------------

def test_idempotent_second_run():
    conn = _conn()
    _seed_valid(conn)
    backfill.run(conn, PAIRS, apply=True)
    conn.commit()
    first = _superseded(conn)
    backfill.run(conn, PAIRS, apply=True)
    conn.commit()
    assert _superseded(conn) == first   # same three values, no drift
    conn.close()


if __name__ == "__main__":
    test_apply_writes_exactly_the_pairs()
    test_refile_pair_links_no_court_assumption()
    test_dry_run_writes_nothing()
    test_missing_target_refuses_whole_run()
    test_non_terminated_source_refuses()
    test_terminated_target_refuses()
    test_an_applied_pair_whose_target_later_terminated_passes()
    test_describe_with_a_missing_source_marks_the_terminated_target()
    test_a_source_in_two_pairs_refuses()
    test_a_source_in_two_unapplied_pairs_refuses()
    test_the_committed_pairs_name_each_source_once()
    test_a_chain_applies_through_an_applied_pairs_terminated_target()
    test_an_applied_pair_still_refuses_on_a_live_source()
    test_an_applied_pair_still_refuses_on_either_docket()
    test_a_source_pointing_elsewhere_is_unapplied_and_its_terminated_target_refuses()
    test_a_source_pointing_elsewhere_refuses_with_a_live_target()
    test_docket_mismatch_refuses()
    test_describe_shows_the_queried_value_and_marks_the_disagreement()
    test_describe_flags_a_missing_row_and_a_live_source()
    test_idempotent_second_run()
    print("ok")
