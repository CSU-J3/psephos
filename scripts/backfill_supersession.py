"""One-off backfill: link a terminated docket to the successor that replaced it (a
circuit appeal, or a refile in the correct venue), via cases.superseded_by (handoff 13, 14).

Forward-pointing on the DEAD row. The circuit-appeal predecessors are terminated and
seedless, so `upsert_case` never rewrites them. The Georgia refile is different: its
M.D. Ga. source is terminated but still a live seed in data/doj_cases.json, so the
collector calls `upsert_case` on it every run -- the asserted value survives anyway
because that function's row dict omits `superseded_by` and `db.upsert` only sets listed
columns. The reverse lookup (successor -> predecessor) is a query, not a column. See
schema.sql cases.superseded_by.

There is no automatic detection here and there shouldn't be. The signal that a tracker
row moved to a successor docket is a diff in data/doj_cases.json, committed and
deterministic since handoff 4. Procedure for the next one:
  1. spot the docket change in the artifact's git history (a state's row gaining a new
     court_id / docket_number), OR a new tracker row for a state that already has one
     (the `Georgia (1)` / `Georgia (2)` refile pattern),
  2. confirm both rows in `cases`: the source row is `terminated`, the successor row is
     live and carries the new docket,
  3. look for a DOCKET CROSS-REFERENCE, the strongest signal available and A1 when it
     exists: does either row's case_entries text name the other's docket number? The
     circuit side prints `Originating case number: <district docket>` when it dockets
     the appeal, and the district side prints `USCA Case Number <circuit docket>` when
     it transmits the record. Measured against the four pairs asserted before handoff
     36, this finds three (PA both directions, NH forward, MD reverse) and correctly
     finds nothing for the Georgia venue refile -- no court transmits a record to a
     refile, so the rule abstains rather than misfiring. Where it is silent, step 1's
     artifact diff is the B2 fallback,
  4. CHECK THE CIRCUIT MAP. A district's appeals go to exactly one circuit by statute,
     so a successor in the wrong circuit is a bad mapping whatever the dockets say.
     Costs nothing -- no API call, no artifact -- and it is the only check here that is
     independent of BOTH CourtListener and the UW tracker, so it is the one that still
     catches an error the two of them agree on. All seven asserted pairs pass: W.D. Pa.
     -> 3d, D.N.H. -> 1st, D. Md. -> 4th, E.D. Ky. -> 6th, E.D. Va. -> 4th, D.N.M. ->
     10th. Run it in the right direction, though: a VENUE REFILE has no circuit step and
     must stay intra-state, which is what makes M.D. Ga. -> N.D. Ga. correct and would
     make an 11th Cir. successor there the error. Settle which kind of successor you
     have (step 2) before applying this, or it fires backwards,
  5. add the (source_id, source_docket, successor_id, successor_docket) pair to PAIRS,
  6. READ THE FIVE COLUMNS FIRST -- case_id, status, superseded_by, updated_at,
     status_checked_at -- and keep the output. apply_links is supposed to touch
     superseded_by and nothing else, and the only way to show that is to diff the after
     against a before. Do not substitute "updated_at doesn't show today's date": the
     seeded Georgia row is upserted by every collector run and already read today's date
     before the handoff-37 apply, so that test flags a clean write as a defect and
     passes vacuously on any row nothing else writes to,
  7. dry-run, paste the table, then --apply, then re-run the dry-run for idempotence.

Dry-run by default: prints each row AS QUERIED against the assertion and writes nothing.
--apply writes and commits. Refusal-first: if ANY pair fails a guard, the whole run
refuses and writes nothing -- a partial mapping is worse than none.

Run from the repo root as a module (like the collectors: puts the repo root on
sys.path so `import config` resolves; `python scripts/...py` would not):
    python -m scripts.backfill_supersession            # dry-run, writes nothing
    python -m scripts.backfill_supersession --apply     # link and commit
"""
from __future__ import annotations

import sys
from collections import Counter

import config
import db

# (source case_id, source docket, successor case_id, successor docket). Asserted from
# the handoff-13/14 recon, not derived -- captions differ at each level so no string
# match links them. Each source row is `terminated`; each successor row carried the docket
# below and was live when its pair applied. An applied pair is a record, and its successor
# may terminate since (verify()).
PAIRS = [
    ("71453026", "2:25-cv-01481", "73582123", "26-2684"),   # PA -> 3d Cir.
    ("71453646", "1:25-cv-00371", "73607684", "26-1783"),   # NH -> 1st Cir.
    ("71980724", "1:25-cv-03934", "73608654", "26-1878"),   # MD -> 4th Cir.
    ("72053306", "5:25-cv-00548", "72193752", "1:26-cv-00485"),  # GA venue refile, M.D. Ga. -> N.D. Ga.
    # The three unseeded district orphans, unblocked by the status-refresh pass: all
    # three read `pending` until 2026-08-10, when refresh_status flipped them on the
    # court's clock, and verify() refused them until it did. Evidence per pair, since
    # they are not all the same strength (step 3 above):
    ("72334676", "3:26-cv-00019", "73674243", "26-5657"),   # KY -> 6th Cir.  B2: no
    #   cross-reference either way. The UW tracker's single Kentucky row was rewritten
    #   in place in 7dbda24 (2026-07-28), kyed/3:26-cv-00019 -> ca6/26-5657, its notes
    #   naming the appeal. Docket corroborates: dismissal with prejudice 07-23, NOA
    #   07-24, circuit `Civil Case Docketed` 07-24, Kentucky appellees on the appeal.
    ("72156765", "3:26-cv-00042", "73690636", "26-2002"),   # VA -> 4th Cir.  A1, reverse:
    #   73690636's first entry, 07-29, reads `Originating case number: 3:26-cv-00042-RCY`.
    ("71982149", "1:25-cv-01193", "73678095", "26-2126"),   # NM -> 10th Cir. A1, forward:
    #   71982149, 07-27, `USCA Information Letter with Case Number 26-2126 for 123 Notice
    #   of Appeal`. This is also the caption-collision pair -- both rows read `United
    #   States v. Oliver`, which is why nothing here matches or displays on caption.
    # The two Second Circuit appeals, 2026-08-15. UNLIKE every pair above, these
    # successors were not acquired from the tracker artifact -- the UW rows still name
    # the district dockets, so the circuit rows exist only because config/sources.yaml
    # seeds them (see the second-role comment there). Evidence per pair is A1 on BOTH
    # sides and independent of the tracker prose that raised the question:
    ("72110170", "3:26-cv-00021", "73686333", "26-2064"),   # CT -> 2d Cir.  Forward, from
    #   72110170's own entries: judgment for defendants and `NOTICE OF APPEAL ... by USA`
    #   both 07-23, plus a clerk's certificate of the record on appeal. Reverse, from the
    #   circuit row's metadata: `appeal_from_str` reads `DISTRICT OF CONNECTICUT (NEW
    #   HAVEN)`. Circuit map agrees -- D. Conn. appeals lie to ca2 and nowhere else.
    ("71457474", "1:25-cv-01338", "73682036", "26-2060"),   # NY -> 2d Cir.  Forward:
    #   71457474 holds judgment 07-10, `NOTICE OF APPEAL` 07-23, and `ELECTRONIC NOTICE
    #   AND CERTIFICATION sent to US Court of Appeals re 103 Notice of Appeal` 07-27.
    #   Reverse: `appeal_from_str` reads `NDNY (SYRACUSE)`. Note the district is the
    #   NORTHERN district of New York, not the Southern -- the caption says only "State
    #   of New York", so the originating court comes from the metadata, not the name.

    # The three Ninth Circuit pairs, and these run the OPPOSITE DIRECTION from every
    # pair above. Elsewhere psephos held the district row and acquired the successor;
    # here it held the CIRCUIT row and acquired the predecessor, because the tracker
    # had already moved each state to its appeal and stopped naming the original
    # (handoff 84/85). So the source rows below were seeded specifically to be
    # superseded, which is why they land unlinked and this step is separate.
    #
    # Evidence is A1 FORWARD from the successor's own record in all three, which is
    # the strongest shape available: the circuit row's `CASE OPENED` entry names the
    # district docket it came from, verbatim and with judge initials. Corroborated by
    # the tracker's per-state `Key decisions: District Court's <date> dismissal`, and
    # by CourtListener's own `date_terminated` on each district row once resolved --
    # three instruments, and the second and third differ in kind from the first.
    # Circuit map: C.D. Cal., D. Or. and D. Ariz. all appeal to the Ninth and nowhere
    # else, so these are appeals rather than venue refiles.
    ("71452580", "2:25-cv-09149", "72356732", "26-1232"),   # CA -> 9th Cir. Entry
    #   2026-03-03 on 72356732: `notice of appeal / petition filed in
    #   2:25-cv-09149-DOC-ADS`. Tracker: District Court's 1/15/26 dismissal.
    ("71363789", "6:25-cv-01666", "72356772", "26-1231"),   # OR -> 9th Cir. Entry
    #   2026-03-03 on 72356772: `... filed in 6:25-cv-01666-MTK`. Tracker: 2/5/26
    #   dismissal, matching this row's own date_terminated exactly -- which is also
    #   the discriminator that picked 71363789 over CourtListener's empty twin
    #   71956700. See the pin comment in config/sources.yaml.
    ("72110941", "2:26-cv-00066", "73443024", "26-3609"),   # AZ -> 9th Cir. Entry
    #   2026-06-04 on 73443024: `... filed in 2:26-cv-00066-SMB`. Tracker: 4/28/26
    #   dismissal, and separately that ca9 stayed THIS appeal on 6/22/26 pending the
    #   CA and OR appeals -- a fact about the appeal, not about the dismissal.

    # The four Shape B pairs, 2026-09-06. These came out of the reconciliation alarm
    # rather than out of an artifact diff spotted by eye: coverage_audit's section 1
    # had been reading 6 for up to seventeen days, and every one of the six was a
    # terminated district row whose successor psephos ALREADY HELD and had already
    # polled. So step 1's signal was present in the artifact the whole time; what was
    # new was reading the alarm. See docs/findings/reconciliation-alarm-2026-09-06.md.
    #
    # The other two firing rows (MN, DC) were deliberately NOT here until Unit A, and
    # the reason is kept rather than deleted because it is what ordered that unit.
    # Their successors were unresolved slug rows holding zero entries: UW spells their
    # courts 'Eighth District' and 'DC Circuit', neither was a key in
    # tracker_uw.COURT_IDS, so court_id came back null and the docket never resolved.
    # Asserting a pair onto an unpolled slug would have linked a real row to a stub.
    # Unit A cleared the preconditions in order -- re-key onto the CourtListener ids
    # (scripts/rekey_slug_cases.py), aliases in COURT_IDS (6470a79), canonicalCourt at
    # the read boundary (7ac866e) -- and the pairs are asserted below.
    ("72021508", "1:25-cv-03967", "74667007", "26-1326"),   # CO -> 10th Cir. A1 forward:
    #   72021508, 2026-08-18, `USCA Case Number 26-1326 for 105 Notice of Appeal filed
    #   by USA`. Reverse is silent -- 74667007 holds one entry, a bare `Civil case
    #   docketed. Preliminary record filed.` naming no district docket. Circuit map:
    #   D. Colo. appeals lie to the Tenth and nowhere else.
    ("72026664", "3:25-cv-00728", "74694778", "26-5375"),   # NV -> 9th Cir. A1 BOTH ways:
    #   forward, 72026664's `NOTICE OF APPEAL as to 94 Judgment` 2026-08-18; reverse,
    #   74694778's `CASE OPENED. A copy of your notice of appeal / petition filed in
    #   3:25-cv-00728-ART-CLB has been received` 2026-08-20. The docket NUMBER looks
    #   wrong for a Ninth Circuit case -- 26-5375 sits in the range this record's D.C.
    #   Circuit rows occupy (26-5243, 26-5296, 26-5301) -- and it was checked for that
    #   reason rather than waved through. The reverse entry settles it: the appeal
    #   itself names the D. Nev. docket. Circuit map agrees, D. Nev. -> 9th.
    ("72054244", "3:25-cv-03398", "74671260", "26-2695"),   # IL -> 7th Cir. A1 forward:
    #   72054244, 2026-08-19, `NOTICE of Docketing Record on Appeal from USCA re 104
    #   Notice of Appeal`, after `Short Record of Appeal Sent to US Court of Appeals`
    #   08-17. Reverse is silent: 74671260's entries carry its own `[26-2695]` bracket
    #   but never the district number. Circuit map: C.D. Ill. -> 7th.
    ("72333329", "3:26-cv-02025", "74676722", "26-3085"),   # NJ -> 3d Cir. A1 BOTH ways:
    #   forward, 72333329's `USCA Case Number 26-3085 for 110 Notice of Appeal (USCA)`
    #   2026-08-20; reverse, 74676722's `CIVIL CASE DOCKETED. Notice filed by Appellant
    #   USA in District Court No. 3:26-cv-02025.` the same day. Circuit map: D.N.J. -> 3d.

    # The two Shape A pairs, 2026-09-07, closing the alarm the Shape B block above
    # opened. Both successors are now numeric-keyed, polled, and canonically
    # classified. Canonicalisation landed FIRST, deliberately: on UW's stored spelling
    # 'Eighth District' does not satisfy isCircuit, so Minnesota's cell would have been
    # born drawing the refile glyph for a circuit appeal.
    ("71453336", "0:25-cv-03761", "74687843", "26-2679"),   # MN -> 8th Cir. A1 forward:
    #   71453336, 2026-08-21, `USCA Case Number 26-2679 for 212 Notice of Appeal to 8th
    #   Circuit filed by United States of America.`, following `NOTICE OF APPEAL TO 8TH
    #   CIRCUIT` 08-18 and `TRANSMITTAL OF APPEAL LETTER TO U. S. COURT OF APPEALS, 8TH
    #   CIRCUIT` 08-19. Reverse ENTRIES are silent -- none of 74687843's entries names
    #   the district docket -- but the reverse METADATA is not: `appeal_from_str` reads
    #   `U.S. District Court for the District of Minnesota`, read fresh 2026-09-07.
    #   Circuit map: D. Minn. -> 8th, and CourtListener's own court id on the successor
    #   is `ca8`, which is independent of UW's 'Eighth District' spelling entirely.
    ("72055344", "1:25-cv-04403", "74671625", "26-5296"),   # DC -> D.C. Cir. A1 reverse,
    #   and the reverse is where the substance is. 74671625, 2026-08-19: `NOTICE OF
    #   APPEAL [2188985] seeking review of a decision by the U.S. District Court in
    #   1:25-cv-04403-RDM filed by USA. Appeal assigned USCA Case Number: 26-5296.` --
    #   a single entry naming BOTH dockets. The forward side is weaker than it looks
    #   and is recorded as such rather than counted: 72055344 carries `NOTICE OF APPEAL
    #   TO DC CIRCUIT COURT` 08-17 and two transmission entries 08-18, but its 08-19
    #   `USCA Case Number` entry is a 16-character stub with no number in it, so the
    #   forward direction establishes that an appeal was taken, not which docket it
    #   became. `appeal_from_str` reads `United States District Court for the District
    #   of Columbia`, read fresh 2026-09-07. Circuit map: D.D.C. -> D.C. Cir., and the
    #   successor's court id is `cadc`.

    # The first pair with NO state on either side, and nothing here depends on one:
    # both rows sue federal agencies, so `state` is NULL by construction and neither
    # appears on /campaign. It is a litigation-channel link only. A1 forward from the
    # predecessor's own record; circuit map: D.D.C. appeals lie to the D.C. Circuit.
    ("71499795", "1:25-cv-03501", "73544809", "26-5243"),   # LWV v. DHS -> D.C. Cir.
    #   Entry 2026-06-29 on 71499795: `USCA Case Number 26-5243 for 113 Notice of
    #   Appeal to DC Circuit Court`. Unlike CT/NY there was no tracker-lag argument
    #   to make -- UW carries neither row -- so this was seeded on the entry alone.

    # Georgia's second hop, the first chain in PAIRS: 72193752 is the target of the
    # venue-refile tuple above and the source here. This hop is an appeal, N.D. Ga. ->
    # 11th Cir. Never collapse it to M.D. Ga. -> 11th Cir., the error step 4 names.
    # A1 both ways: forward, 72193752's ECF 151, 2026-11-03, `USCA Acknowledgment of
    # 149 Notice of Appeal ... Case Number 26-14057-JJ`, read off CourtListener (entry
    # 484881655, created there 2026-11-09, after fdde7e0 un-seeded the row, so it is
    # absent from case_entries); reverse, 75088916's originating-court record:
    # docket_number 1:26-cv-00485, appeal_from gand, NOA 2026-10-30. Circuit map: N.D.
    # Ga. -> 11th. Applied 2026-12-13 on Corey's order of 2026-12-11, the pairs' step 3.
    ("72193752", "1:26-cv-00485", "75088916", "26-14057"),  # GA N.D. Ga. -> 11th Cir.

    # West Virginia, the pair docs/audit-acks.yaml held blocked from 2026-09-18 while
    # CourtListener reported the source pending. 72335259 read terminated at its status
    # check of 2026-10-17T04:41:24Z: date_terminated 2026-09-28, ECF 64 granting DOJ's
    # own motion for entry of judgment, after ECF 56 (7/13) granted the motions to
    # dismiss under Rule 12(b)(6). A1 both ways, both in case_entries: forward,
    # 72335259's ECF 63 (entry 90139, 2026-09-15), `NOTICE OF APPELLATE CASE OPENING BY
    # 4CCA re: 61 Notice of Appeal to the 4CCA in 4CCA Case No. 26-2262`; reverse,
    # 74793201's first entry (90206, the same day), `Case docketed. Originating case
    # number: 2:26-cv-00156.` Circuit map: S.D. W. Va. -> 4th. Applied 2026-12-15 on
    # Corey's order of 2026-12-11, the pairs' step 5, with its acknowledgement deleted.
    ("72335259", "2:26-cv-00156", "74793201", "26-2262"),   # WV -> 4th Cir.

    # Washington, the district row the tracker still names: its successor is a config
    # seed (2026-12-15, config/sources.yaml, beside Connecticut's), bound by collect
    # 49699782119 on 2026-12-16. 71982380 read terminated at its status check of
    # 2026-09-23T04:54:31Z: date_terminated 2026-09-22, the ECF 97 judgment after ECF 96
    # dismissed for failure to state a claim. A1 both ways, all in case_entries: forward,
    # 71982380's entry 93738 (2026-10-30), `NOTICE OF APPEAL (26-7368) to Ninth Circuit
    # re 97 Judgment`, and 93739 (11-04), `TIME SCHEDULE ORDER /USCA CASE NUMBER 26-7368
    # as to 98 Notice of Appeal`; reverse, 75070730's first entry (94287, 11-04), `CASE
    # OPENED. A copy of your notice of appeal / petition filed in 3:25-cv-06078-KKE has
    # been received`. Circuit map: W.D. Wash. -> 9th. It runs the usual direction, district
    # held and circuit acquired, unlike the three Ninth Circuit pairs above. Applied
    # 2026-12-16 on Corey's order of 2026-12-15, after the bind. The tracker still lists
    # 71982380, so it stays polled while superseded, as Georgia's M.D. Ga. row did.
    ("71982380", "3:25-cv-06078", "75070730", "26-7368"),   # WA -> 9th Cir.

    # Utah, the pair Corey ruled on 2026-12-24 for docs/audit-acks.yaml to hold blocked
    # under `successor_held` while CourtListener served no docket for 26-4170. Collect
    # 51680973955 bound it as 75571547 at 2026-12-24T22:52:40Z, the same day, so that
    # entry never landed. 84966de (2026-12-23) moved the tracker's Utah row to 26-4170,
    # un-seeding 72334921, which read terminated at its status check of
    # 2026-10-24T04:49:21Z: date_terminated 2026-10-23, the ECF 69 judgment. The A1
    # evidence runs forward, 72334921's ECF 73 (2026-12-22), `USCA Case Number Case
    # Appealed to Tenth Circuit: 26-4170 for 71 Notice of Appeal`, after ECF 71's notice
    # (12-21). The circuit's nine entries name no district docket, and the reverse
    # metadata, read 2026-12-25, names the district: 75571547's own appeal_from is utd and
    # its `appeal_from_str` reads `United States District Court for the District of Utah -
    # Salt Lake City`, and its originating-court record (1072846) carries docket_number
    # 2:26-CV-00166, filed 2026-02-26 as 72334921 was, NOA 2026-12-21, assigned_to_str
    # David Barlow, the judge who signed ECF 69. The circuit map agrees, D. Utah -> 10th.
    # Both rows read `United States v. Henderson`, NM's caption collision again; the
    # tracker's caption is United States v. Utah. Ruled 2026-12-25 (Corey).
    ("72334921", "2:26-cv-00166", "75571547", "26-4170"),   # UT -> 10th Cir.

    # Common Cause v. DOJ, the second pair with no state on either side, on the LWV
    # precedent above: both rows sue a federal agency, so neither appears on /campaign.
    # Its successor is a config seed (2026-12-30, config/sources.yaml), since the UW
    # tracker carries neither row, bound by collect 52862858240 on 2026-12-30 (data
    # commit 1d629cd) as rows 94468 to 94499. 73218916 read terminated at its status
    # check of 2026-10-10T06:07:45Z: date_terminated 2026-10-09, the ECF 52 order vacating
    # DOJ's Voter List Maintenance Policy. A1 both ways, both in case_entries: forward,
    # 73218916's row 93600 (CourtListener 481968584, 2026-10-19), `USCA Case Number
    # 26-5362 for 55 Notice of Appeal to DC Circuit Court`; reverse, 74980940's row 94468
    # (481920410, the same day), `NOTICE OF APPEAL [2198767] seeking review of a decision
    # by the U.S. District Court in 1:26-cv-01352-SLS`. The circuit map agrees, D.D.C. ->
    # D.C. Cir. 73218916 stays seeded and polled while superseded, as Georgia's M.D. Ga.
    # row is, since the district court still rules on its judgment (docs/gates.yaml,
    # `doj-voter-list-policy-vacated`). Ruled 2026-12-29 (Corey), to follow the bind.
    ("73218916", "1:26-cv-01352", "74980940", "26-5362"),   # Common Cause -> D.C. Cir.
]


def _case(conn, case_id):
    """The row as the guards see it. `court` is display-only; verify() ignores it."""
    return conn.execute(
        "SELECT case_id, status, docket_number, court, superseded_by FROM cases "
        "WHERE case_id = ?",
        (case_id,),
    ).fetchone()


def _applied(src, tgt_id) -> bool:
    """A pair is APPLIED when its source row already carries superseded_by = its target:
    --apply wrote it, and it is a record from then on (verify()'s docstring)."""
    return src is not None and src["superseded_by"] == tgt_id


def describe(conn, pairs) -> list[str]:
    """The dry-run table: every value READ from `cases`, checked against the assertion.

    This is not a reprint of PAIRS, and the distinction is the whole point. Until
    handoff 36 main() printed the constant, so the review gate showed only its own
    input -- the four pairs already applied went through a dry-run that verified
    nothing, and a `--apply` that silently corrupted a docket number would have looked
    identical to one that worked. `!=` marks a field disagreeing with the assertion,
    which is the same condition verify() refuses on, shown per field instead of only in
    aggregate.

    No captions, deliberately. Two rows in `cases` share `United States v. Oliver` and
    they are the two halves of the NM pair, so a caption column renders that pair as a
    row linked to itself. Match and display on case_id -- the standing invariant."""
    lines: list[str] = []
    for src_id, src_dock, tgt_id, tgt_dock in pairs:
        applied = _applied(_case(conn, src_id), tgt_id)
        for role, cid, asserted in (("source", src_id, src_dock), ("target", tgt_id, tgt_dock)):
            row = _case(conn, cid)
            if row is None:
                lines.append(f"    {role:<6} {cid:<9}  ROW MISSING (asserted docket {asserted})")
                continue
            dock = row["docket_number"] or "-"
            dock_note = "" if dock == asserted else f"!= {asserted}"
            status = (row["status"] or "").lower()
            if role == "source":
                status_note = "" if status == "terminated" else "!= terminated"
            elif status != "terminated":
                status_note = ""
            else:
                # An applied pair's target may terminate (verify()), and the table says so
                # in place of the refusal mark it carries on an unapplied pair.
                status_note = "applied" if applied else "!= a live docket"
            lines.append(
                f"    {role:<6} {cid:<9}  docket {dock:<15} {dock_note:<18}"
                f"status {row['status'] or '-':<11} {status_note:<17}{row['court'] or '-'}")
        lines.append("")
    return lines


def verify(conn, pairs) -> list[str]:
    """Guard every pair BEFORE any write, so one bad pair refuses the whole run. Returns
    the list of failures (empty = all pass): source present, terminated and linked to no
    other row, target present, both dockets matching the asserted numbers, and an
    unapplied pair's target not terminated.

    An APPLIED pair is a record (Corey's order of 2026-12-11, the pairs' step 2): its
    source already carries superseded_by = its target, so it is checked on its two
    dockets and its source's status alone. Its target may terminate since, as a successor
    does when it is itself superseded. The committed PAIRS refused every run from
    2026-10-02T05:53Z, when refresh_status read the Georgia refile's target, 72193752,
    terminated (date_terminated 2026-09-30). Before this rule each circuit target here
    would have refused the same way, from the first refresh_status read after its appeal
    ended. The live-target guard stays on every unapplied pair
    (test_terminated_target_refuses).

    A source named in two pairs refuses. superseded_by holds one successor, so the second
    pair's --apply would overwrite the first's record. Before this rule the first pair's
    terminated target was what refused that shape, Georgia's collapse to M.D. Ga. ->
    11th Cir. among them (test_a_source_in_two_pairs_refuses).

    A source whose superseded_by already names a different target refuses, whatever that
    target's status (Corey, 2026-12-13). Before this rule such a pair counted as
    unapplied, so a live target passed and --apply overwrote the record: Georgia's refile
    tuple edited in place to 75088916 would have done it with no refusal. A correction to
    a record takes an explicit unlink first, outside this script
    (test_a_source_pointing_elsewhere_refuses_with_a_live_target)."""
    errs: list[str] = [
        f"{sid}: source in {n} pairs, and superseded_by holds one successor"
        for sid, n in Counter(p[0] for p in pairs).items() if n > 1
    ]
    for src_id, src_dock, tgt_id, tgt_dock in pairs:
        src, tgt = _case(conn, src_id), _case(conn, tgt_id)
        if src is None:
            errs.append(f"{src_id}: source row missing")
            continue
        if src["superseded_by"] is not None and src["superseded_by"] != tgt_id:
            errs.append(f"{src_id}: source superseded_by {src['superseded_by']!r}, expected "
                        f"NULL or {tgt_id!r}; a correction to a record takes an explicit "
                        "unlink first, outside this script")
        if tgt is None:
            errs.append(f"{tgt_id}: target row missing")
            continue
        if (src["status"] or "").lower() != "terminated":
            errs.append(f"{src_id}: source status {src['status']!r}, expected 'terminated'")
        if not _applied(src, tgt_id) and (tgt["status"] or "").lower() == "terminated":
            errs.append(f"{tgt_id}: target status is 'terminated', expected a live docket")
        if src["docket_number"] != src_dock:
            errs.append(f"{src_id}: source docket {src['docket_number']!r} != expected {src_dock!r}")
        if tgt["docket_number"] != tgt_dock:
            errs.append(f"{tgt_id}: target docket {tgt['docket_number']!r} != expected {tgt_dock!r}")
    return errs


def apply_links(conn, pairs) -> int:
    """Set superseded_by on each district row. Idempotent -- rewriting the same value has
    no effect. Returns the count of district rows now pointing at their circuit row."""
    for src_id, _sd, tgt_id, _td in pairs:
        conn.execute("UPDATE cases SET superseded_by = ? WHERE case_id = ?", (tgt_id, src_id))
    return sum(
        1 for src_id, _sd, tgt_id, _td in pairs
        if (conn.execute("SELECT superseded_by FROM cases WHERE case_id = ?", (src_id,))
            .fetchone() or [None])[0] == tgt_id
    )


def run(conn, pairs, apply: bool) -> tuple[list[str], int]:
    """Verify, then (only if all pass and apply) write. Refusal-first: any guard failure
    aborts with zero writes. Returns (errs, linked). conn-parameterized so tests drive it
    against a temp DB and never touch Turso."""
    errs = verify(conn, pairs)
    if errs:
        return errs, 0
    if not apply:
        return [], 0
    return [], apply_links(conn, pairs)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    apply = "--apply" in argv

    config.load_env()
    db.init_db()
    conn = db.connect()
    try:
        print(f"  {len(PAIRS)} pair(s). Every value below is READ from `cases`; `!=` marks a")
        print("  field disagreeing with the assertion in PAIRS, which is what verify() refuses")
        print("  on. Each pair prints source (must be terminated) then target (must be live,")
        print("  or `applied` on a pair --apply already wrote); `court` appears in no tuple, so")
        print("  reading it here is the proof of a real read.\n")
        for line in describe(conn, PAIRS):
            print(line)
        errs, linked = run(conn, PAIRS, apply)
        if errs:
            print("\n  REFUSED -- guard failures, nothing written:", file=sys.stderr)
            for e in errs:
                print(f"    - {e}", file=sys.stderr)
            return 1
        if not apply:
            print("\n  DRY-RUN -- all guards pass, nothing written. Re-run with --apply.")
            return 0
        conn.commit()
        print(f"\n  APPLIED -- {linked} of {len(PAIRS)} source rows linked to their successor.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
