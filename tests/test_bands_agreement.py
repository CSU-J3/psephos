"""`web/lib/staleness.ts`'s constants must agree with the files they were copied from.

WHY A COPY EXISTS AT ALL. `docs/bands.yaml` is the one place a band edge is written, the
staleness element's stall edge `finish_gap.far` among them. No route in the read layer
reads YAML, so the page carries the edge as a literal -- and a
literal copied out of a moving file is exactly the shape this repo has been bitten by
before. The same pattern guards the other constants the web layer duplicates
(`test_court_alias_agreement`, `test_presidential_types_agreement`): assert the two
sources against each other, in a test that fails when one of them moves.

WHAT WOULD HAPPEN WITHOUT IT. `finish_gap.far` is an observed maximum, declared
2026-12-26 on one gap, 20m02s past the next longest healthy gap and 2h35m40s short of
12-04's censored 13h44m19s. When it moves, the page would keep
comparing against yesterday's edge and nothing anywhere would go red: the element would
name a stall on a live cron, or stop naming one on a dead cron, with every test green.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools import window_table as wt  # noqa: E402

STALENESS = REPO / "web" / "lib" / "staleness.ts"


def _ts_number(name: str) -> int:
    """The declared value of a `export const NAME = <expr>;` line, evaluated as the
    arithmetic it is written as -- so the test reads what the file says rather than a
    number someone also wrote in a comment."""
    src = STALENESS.read_text(encoding="utf-8")
    m = re.search(r"export const " + name + r"\s*=\s*([^;]+);", src)
    assert m, f"{name} is not declared in {STALENESS.name}"
    expr = m.group(1).split("//")[0].strip()
    assert re.fullmatch(r"[\d_\s*+()\-]+", expr), f"{name} is not plain arithmetic: {expr!r}"
    return int(eval(expr, {"__builtins__": {}}, {}))  # noqa: S307 -- shape asserted above


def test_the_stall_edge_agrees_with_the_declared_band():
    """The join. `finish_gap.far` is declared in docs/bands.yaml; the page's literal must
    equal it to the millisecond."""
    declared = wt.load_bands().finish_gap_far
    assert _ts_number("FINISH_GAP_FAR_MS") == int(declared.total_seconds() * 1000)


def test_the_page_carries_no_retired_cutoff():
    """`heartbeat_far` set the old element's cutoff and retired with it (ruled 2026-12-26). A
    literal left behind would be a second edge nothing joins to the file."""
    src = STALENESS.read_text(encoding="utf-8")
    assert "HEARTBEAT_FAR_MS" not in src


def test_the_slots_agree_with_the_cron_table():
    src = STALENESS.read_text(encoding="utf-8")
    hours = re.search(r"export const SLOT_HOURS = \[([^\]]+)\]", src)
    assert hours, "SLOT_HOURS is not declared"
    assert [int(x) for x in hours.group(1).split(",")] == list(wt.SLOT_HOURS)
    assert _ts_number("SLOT_MINUTE") == wt.SLOT_MINUTE
