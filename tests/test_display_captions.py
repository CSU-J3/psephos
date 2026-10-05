"""Display captions (shape ruled 2026-09-27; built 2026-10-05, the EO 14248 unit's ruling 4).

The stored caption is CourtListener's case_name, verbatim, and the collector never rewrites
it. A config seed's `display_caption` is the one exception: `upsert_case` writes it on every
run, NULL where the seed sets none, and the page reads COALESCE(display_caption, caption).
Never title-cased in code -- the seed carries the words, since NAACP, DSCC and USPS would
break.

The rule the seeds follow (config/sources.yaml): a seed sets a display caption where
CourtListener's caption is in capitals, or where two different suits would otherwise read
alike. Held to it here, on the executive-order class's counted suits: none reads in
capitals, and no two read alike. LULAC's 2025 and 2026 suits share CourtListener's caption,
as do California's, which is what the rule exists for.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import db  # noqa: E402
from collectors import litigation as lit  # noqa: E402

SCHEMA = str(REPO / "schema.sql")
EO = "executive-order"
APPELLATE = re.compile(r"\bcircuit\b|\bSupreme Court\b", re.I)


def _seeds() -> list[dict]:
    return yaml.safe_load((REPO / "config" / "sources.yaml").read_text(encoding="utf-8"))["litigation"]["seed_cases"]


def _held() -> list[dict]:
    return json.loads((REPO / "data" / "cases.json").read_text(encoding="utf-8"))


# --- the collector writes it, and never touches the caption -----------------------------


@pytest.fixture
def conn(tmp_path):
    path = str(tmp_path / "t.db")
    db.init_db(path, schema=SCHEMA)
    c = db.connect(path)
    yield c
    c.close()


def _row(conn, case_id):
    r = conn.execute("SELECT caption, display_caption FROM cases WHERE case_id = ?", (case_id,)).fetchone()
    return tuple(r)


DOCKET = {"case_name": "DSCC v. TRUMP", "date_filed": "2026-04-01", "date_terminated": None,
          "absolute_url": "/docket/73131864/dscc-v-trump/"}
SEED = {"caption": "DSCC v. Trump", "display_caption": "DSCC v. Trump", "docket_number": "1:26-cv-01114",
        "court": "D.D.C.", "category": EO}


def test_a_seeds_display_caption_is_written_beside_courtlisteners_caption(conn):
    lit.upsert_case(conn, "73131864", SEED, DOCKET)          # a fresh resolve
    conn.commit()
    assert _row(conn, "73131864") == ("DSCC v. TRUMP", "DSCC v. Trump")
    lit.upsert_case(conn, "73131864", SEED, None)            # a reuse run
    conn.commit()
    assert _row(conn, "73131864") == ("DSCC v. TRUMP", "DSCC v. Trump")


def test_a_seed_that_drops_its_display_caption_clears_it(conn):
    lit.upsert_case(conn, "73131864", SEED, DOCKET)
    lit.upsert_case(conn, "73131864", {k: v for k, v in SEED.items() if k != "display_caption"}, None)
    conn.commit()
    assert _row(conn, "73131864") == ("DSCC v. TRUMP", None)


def test_a_blank_display_caption_is_none_and_the_words_are_never_recased(conn):
    lit.upsert_case(conn, "73131864", {**SEED, "display_caption": "   "}, DOCKET)
    lit.upsert_case(conn, "1", {**SEED, "display_caption": " NAACP v. USPS (2020) "}, DOCKET)
    conn.commit()
    assert _row(conn, "73131864")[1] is None
    assert _row(conn, "1")[1] == "NAACP v. USPS (2020)"


def test_the_schema_and_the_live_migration_both_carry_the_column(conn):
    assert ("cases", "display_caption", "TEXT") in db._MIGRATIONS
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cases)").fetchall()}
    assert "display_caption" in cols


# --- the page reads it first, everywhere it reads a caption -----------------------------


ALLOWED = ("COALESCE(display_caption, caption) AS caption",
           "COALESCE(c.display_caption, c.caption) AS c_caption")


def test_every_page_query_reads_the_display_caption_first():
    """A query that selected the bare caption would show CourtListener's capitals, or two
    different suits alike, on whatever surface it feeds."""
    src = (REPO / "web" / "lib" / "db.ts").read_text(encoding="utf-8")
    sqls = [m.group(1) for m in re.finditer(r"`([^`]*\bSELECT\b[^`]*)`", src)]
    readers = [q for q in sqls if re.search(r"\bcaption\b", q)]
    assert len(readers) == 7, len(readers)
    for q in readers:
        rest = q
        for a in ALLOWED:
            rest = rest.replace(a, "")
        assert not re.search(r"\bcaption\b", rest), q


# --- the rule the seeds follow ---------------------------------------------------------


def _capitals(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.6


def caption_problems(seeds: list[dict], held: list[dict]) -> list[str]:
    """For the class's counted suits -- each pinned class seed on a trial court -- the
    caption the page shows: the seed's display caption, else the held row's caption, else
    the seed's own until it binds."""
    held_by = {str(r["case_id"]): r for r in held}
    shown = {}
    for s in seeds:
        if s.get("category") != EO or APPELLATE.search(s.get("court") or ""):
            continue
        cid = str(s.get("case_id") or "")
        shown[cid] = (s.get("display_caption") or (held_by.get(cid) or {}).get("caption")
                      or s.get("caption") or "")
    out = [f"{cid}: {c!r} reads in capitals; give its seed a display_caption"
           for cid, c in shown.items() if _capitals(c)]
    seen: dict[str, str] = {}
    for cid, c in shown.items():
        key = c.strip().lower()
        if key in seen:
            out.append(f"{seen[key]} and {cid} both read {c!r}; tell them apart in display_caption")
        else:
            seen[key] = cid
    return out


def test_no_counted_suit_reads_in_capitals_and_no_two_read_alike():
    assert caption_problems(_seeds(), _held()) == []


def _suit(cid, caption, display=None, court="D.D.C."):
    s = {"caption": caption, "docket_number": f"1:26-cv-{cid[-5:]}", "court": court, "category": EO,
         "order": "EO 14248", "case_id": cid}
    if display:
        s["display_caption"] = display
    return s


def test_a_capitals_caption_with_no_display_caption_is_a_problem():
    held = [{"case_id": "69826986", "caption": "DEMOCRATIC NATIONAL COMMITTEE v. TRUMP"}]
    assert caption_problems([_suit("69826986", "Democratic National Committee v. Trump")], held) == [
        "69826986: 'DEMOCRATIC NATIONAL COMMITTEE v. TRUMP' reads in capitals; give its seed a display_caption"]
    fixed = _suit("69826986", "Democratic National Committee v. Trump", "Democratic National Committee v. Trump")
    assert caption_problems([fixed], held) == []


def test_two_suits_alike_are_a_problem_until_their_display_captions_differ():
    held = [{"case_id": "69823792", "caption": "LEAGUE OF UNITED LATIN AMERICAN CITIZENS v. EXECUTIVE OFFICE OF THE PRESIDENT"},
            {"case_id": "73134260", "caption": "LEAGUE OF UNITED LATIN AMERICAN CITIZENS v. EXECUTIVE OFFICE OF THE PRESIDENT"}]
    lulac = "League of United Latin American Citizens v. Executive Office of the President"
    alike = [_suit("69823792", lulac, lulac), _suit("73134260", lulac, lulac)]
    assert [p for p in caption_problems(alike, held) if "both read" in p] == [
        f"69823792 and 73134260 both read {lulac!r}; tell them apart in display_caption"]
    apart = [_suit("69823792", lulac, f"{lulac} (2025)"), _suit("73134260", lulac, f"{lulac} (2026)")]
    assert caption_problems(apart, held) == []


def test_an_appeal_is_not_counted_so_it_may_share_its_suits_caption():
    seeds = [_suit("73141063", "State of California v. Trump"),
             _suit("73568304", "State of California v. Trump", court="First Circuit")]
    assert caption_problems(seeds, []) == []


def test_an_override_is_never_on_a_docket_the_tracker_also_lists():
    """The tracker is the last writer and its rows carry no display caption, so it would
    clear an override on a docket it also lists, every run."""
    tracker = json.loads((REPO / "data" / "doj_cases.json").read_text(encoding="utf-8"))
    listed = {(r.get("docket_number"), r.get("court")) for r in tracker}
    both = [s["docket_number"] for s in _seeds()
            if s.get("display_caption") and (s.get("docket_number"), s.get("court")) in listed]
    assert both == []
