"""Recheck flags: order-like docket entries on a watched docket -- one a gate lists, above
its last reading, or one cleared by a no-claim-order reason, filed after its read-through
date. Read-only. Writes nothing to the database
and nothing to the register.

    python -m tools.recheck_flags                          # the report, as section 9 prints it
    python -m tools.recheck_flags --fragment               # a reading's YAML, per listed docket
    python -m tools.recheck_flags --comment-body F --posted P   # audit.yml's flag comment

RULED 2026-09-29 (Corey), on the D0 of that day (docs/status.md, *The SAVE-system stay
READ ...*, ruling (3)). An authored gate lists, in `record_instruments`, the held dockets
its falsifier names. Each listed docket carries a READING in the gate's `record_read`: the
day a person read it against the claim and `through_entry_id`, MAX(case_entries.id) held
at that reading. A FLAG is an entry above that watermark whose text is order-like by the
test below. A flag is a prompt to read, never a verdict: this module decides nothing about
what an order means, and it never turns a run red.

AN ID WATERMARK, NOT A DATE. `entry_at` is a filing date with no time, RECAP backfills
late (the D0 measured at least 56 of 219 window rows arriving two or more days after
their `entry_at`), and ids do not follow dates even within a docket. The id is the one
column that orders arrivals.

THE TEST, WIDENED 2026-12-16 (point 5, on Corey's rulings of that day and 2026-12-17's).
It replaced V4, the D0 of 2026-09-29's measured prototype, which read an order head,
trimmed a procedural subject and read a short form through its twin: 15 flags on that
D0's window, 8 true, 7 false, 0 missed.
  - NORMALISE: strip what comes before the document type, the docket systems' prefixes
    ("[11318591] ", "ECF FILER:", "***DOCUMENT LOCKED***", "Judge X: ", though never the
    Eighth Circuit's "JUDGE ORDER:") and the courts' leading markup ("///", "(Text-Only)",
    "EO:", "*AMENDED by (Doc. 50 )"). A removed or entered-in-error row never flags.
  - HEAD: the text BEGINS with a document type. Up to three modifiers from HEAD_MODIFIERS
    ("ENDORSED", "JUDGE", "AMENDED CLERK'S", "MEMORANDUM DECISION AND", hyphened or not)
    come before order(s), ordered, opinion, judgment or mandate, or before one of the whole
    forms in HEAD_TYPES (a summary order, a temporary restraining order, a filed order or
    opinion). "[Amended] notice of [civil|criminal|interlocutory|cross] appeal" and "per
    curiam" are heads too. THE MODIFIER LIST IS CLOSED (Corey, 2026-12-16): a text opening
    on any other word is unheaded, so a party's "PROPOSED ORDER", "CORRECTED PROPOSED ORDER"
    or "MOTION for Entry of Final Judgment" is never a head, and a form goes in only by a
    ruling and a re-test. "CORRECTED" went in so on 2026-12-17: a corrected order is the
    court's own, as an amended one is, and it moved one held reading (91200, below).
  - NOTICES: a notice of appeal flags and is never trimmed, and so is a self-executing
    notice or stipulation of voluntary dismissal. A motion is never a head, whatever it
    asks for (2026-12-11); like any unheaded text, it flags only by DISPO reading a
    disposition in it.
  - TRIM: an order head whose text names a procedural subject (pro hac vice, extension,
    briefing schedule, amicus, seal, transcript, scheduling, supplemental authority,
    judicial notice ...) is dropped, and a protected operative term anywhere in it keeps it
    (injunct, enjoin, stay, abeyance, dismiss, judgment, vacat, remand, certiorari, en
    banc, consolidat, transfer, mandate, affirm, revers ...). A summary-judgment motion's
    name protects nothing, so a scheduling or amicus order that names one is dropped. An
    order that decides one keeps its protection: a ruling verb with that motion next
    ("granting", "denying", D. Mass.'s "allowing"), the motion and then "is granted" in the
    same sentence, or a head naming the order as on or resolving the motions.
  - DISPO: a disposition reported in a non-order entry also flags -- "application for
    stay was granted" in a Supreme Court clerk's letter, a certiorari petition docketed.
  - SHORT FORMS: a description of 60 characters or fewer is a short form. One whose twin
    on the same entry number is itself an order takes that twin's reading, flagged or not.
    One with no entry number takes the reading of a same-day order carrying every content
    word it has. A BARE short form, its words all head words ("Order", "Order filed", "SO
    ORDERED", "Endorsed Order - not on motion"), is read only through an entry-number
    twin. A short form with no order twin flags as UNREADABLE, its content only in the
    PDF: its head can't say what it does, and a missed operative order costs more than a
    noise flag (Corey, 2026-12-16).

MEASURED 2026-12-16, read-only. The D0 of that day labelled 792 entries blind, three
lenses each under a checked launcher (docs/reads/2026-12-16-p5-d0-*). The widened test
flags all 24 flag-worthy (V4: 8), 15 of the 30 split (V4: 0) and 13 of the 738 skips (V4:
9). On the two EO 14248 dockets the D0 read off CourtListener it raises 12 flags, 3 of them
noise (V4: 17, 9 noise). Of V4's 15 distinct verdicts, the 7 operative flag and 1 of the 8
noise unflags. Over the 7,686 rows held that day it flags 511 (V4: 476), 41 more and 6
fewer, none of the 6 labelled. "CORRECTED" among the modifiers moved one of those
readings: the Fourth Circuit's "Order filed" 91200, a D0 skip, takes its order twin
93265's reading ("Corrected ORDER filed granting Motion to file separate brief",
trimmed), where it flagged as unreadable. On the D0 of 2026-09-29's window it flags 17, 8
true, 9 false and 0 missed (V4: 15, 8, 7 and 0). The D0's labels and the verdicts' texts
are the fixtures in tests/fixtures/recheck_flags_widened.json.

ITS LIMITS, STATED. It was fitted to the labels it is measured on: the readers labelled
blind, and the patterns came after. Seven of V4's noise verdicts stay flagged, because no
form separates them from an operative order (Corey, 2026-12-16): the D. Mass. copies of a
USCA judgment and its mandates (93545, 93554, 93684, 93685) read as the operative 94258 and
94259 do, 94031 ("Order on Motion for Order") is a short form with no order twin to read
it, and 93406 and 93769 carry "consolidated" and "stay" in a clause recounting earlier
rulings. A flag on such a form in the widened test's period is a flag like any other, and
a noise order's verdict is noise. A twin opening on a word outside the closed list is no
order to the twin rule either, so a short form on its entry number flags as unreadable.
The ruling of 2026-09-29 stands: other courts' forms are added and re-tested before any
EO 14248 docket seeds, whatever its court. The collector's own `is_substantive` matches
substrings ("recorder", "border") and is not reused here, and collectors/cl_twins.py
keeps V4's helpers as its own, its rule having been checked under them.

WHAT IT WATCHES. Every docket a gate lists, from its reading's id watermark. And, since
Corey's ruling of 2026-09-29, every docket that passes assert-gates check 5 by a
NO-CLAIM-ORDER reason, from that reason's `read_through` date: the date works as its
watermark, so an order-like entry FILED after it flags as a listed docket's would, and the
flag says the reason needs re-ruling. (A date, not an id, as ruled: such a docket has no
reading to carry an id. An entry filed on or before the date but ingested later does not
flag.) A consolidated member is watched only through its listed lead.

THE VERDICT CLASSES (ruled 2026-09-29): operative (a flag that bears on a claim, "true");
noise (a flag that does not, "false"); missed (an operative entry the test did not flag);
duplicate (the same order or notice held as a second row -- one docket entry under its
short and its full description, the later row of the pair -- its own class, not false);
unread (open until its text is read: the report lists every unread verdict whatever the
watermark, and the fragment re-offers it). A no-claim-order docket's verdicts ride on its
reason, `gate_coverage.verdicts` on the seed, since it has no reading. The test stays pinned during the
measurement; the duplicate count is evidence for its revision at the period's end.

THE MEASUREMENT. Every flag gets a verdict at its recheck -- operative or noise -- and
the reader skims the unflagged entries since the watermark and records any operative one
as missed; the verdicts ride on the reading (`record_read[].verdicts`) and ACCUMULATE: a
moved reading keeps every verdict its docket has had, so the tally is the period's, not
the latest interval's (review of this build, 2026-09-29). The bar for an
alarm, ruled, and not yet in force: no missed operative order across the period and at
most a third of flags false, over at least 30 distinct verdicts and through the period's
end. Duplicates leave its denominator (Corey, 2026-12-11), so the 30 are distinct verdicts.
Until then this is a report line (coverage_audit section 9) and a standing-issue comment.

TWO PERIODS (Corey, 2026-12-12, ruling 3, and 2026-12-16). Point 5 replaced the test being
measured, so V4's period, from 2026-09-29, closed at its landing. Its final reading is
OLD_TEST_FINAL: 15 distinct verdicts (7 operative, 8 noise, 0 missed), inconclusive below
30. The widened test's period starts above PERIOD_START_ID, the highest entry id held at
its landing: a verdict on an entry above that id counts there, under the same bar, through at
least PERIOD_END, 44 days on, V4's own span from 09-29 to 11-12. The verdicts at or below the
id stay on their readings and count toward nothing new. The report prints the closed reading
as a fixed line and names any change to those verdicts, its class totals against
OLD_TEST_FINAL and every verdict and pair against OLD_TEST_DIGEST, rather than folding it in.

COUNT-ONCE (Corey, 2026-12-11, ruled into the tally 2026-12-12; widened 2026-12-16). Two
kinds of entry take an order's verdict and count once with it: a mandate entered the same
day as its judgment, and a docket's copy of another docket's order, whatever its date (the
First Circuit's judgment of 2026-12-15 in 26-1774, docketed the same day on the D. Mass.
docket as "USCA Judgment"). A reading names each such pair in `counts_once`, the folded
entry's id -> the order's id. The folded entry carries its verdict on that reading, and the
order carries the same verdict on that reading or on another reading of the same gate; the
tally counts the order and skips the folded entry. A later-day mandate is no pair: it is
what puts the judgment into effect below, and it keeps a verdict of its own.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
GATES_PATH = ROOT / "docs" / "gates.yaml"

VERDICTS = ("operative", "noise", "missed", "duplicate", "unread")
SLOT = "operative | noise | duplicate | unread"   # a fragment's placeholder, to be edited
READING_KEYS = {"docket", "read_on", "through_entry_id", "through_entry_at", "verdicts",
                "counts_once"}
OPTIONAL_READING_KEYS = {"verdicts", "counts_once"}
COUNTED_ONCE = "counted once"   # the tally's key for folded mandates, outside VERDICTS
# The ruled bar, restated where the report prints it.
VERDICTS_NEEDED = 30
# The widened test's period (Corey, 2026-12-12, ruling 3, and 2026-12-16): above the highest
# entry id held at its landing, for at least V4's own span of 44 days.
PERIOD_START = "2026-12-17"
PERIOD_START_ID = 94321
PERIOD_DAYS = 44
PERIOD_END = (dt.date.fromisoformat(PERIOD_START) + dt.timedelta(days=PERIOD_DAYS)).isoformat()
# V4's final reading, its period closed at the widened test's landing: inconclusive below
# VERDICTS_NEEDED distinct verdicts.
OLD_TEST_FINAL = {"operative": 7, "noise": 8, "missed": 0, "duplicate": 25, "unread": 0,
                  COUNTED_ONCE: 4}
# closed_digest() of the register as the period closed: every verdict at or below
# PERIOD_START_ID, with its pair, so an edit that keeps the totals level is named too.
OLD_TEST_DIGEST = "314ec8159419aca502b98df22c90f3d05b525ef181d079299b9d67841a64b6f3"
COURTLISTENER_DOCKET = "https://www.courtlistener.com/docket/{}/"
MARKER = re.compile(r"<!--\s*recheck-flags:\s*([\d,\s]*)-->")

# --------------------------------------------------------------------------- #
# The order-like test, widened 2026-12-16 (point 5, on Corey's rulings of that day)
# --------------------------------------------------------------------------- #
_LEAD = re.compile(
    r"^\s*(?:\[\d+\]\s*)+"                       # 10th Cir: "[11318591] "
    r"|^\s*ECF FILER:\s*"                         # 3d Cir
    r"|^\s*\*{3}DOCUMENT LOCKED\*{3}\s*"          # 8th Cir
    r"|^\s*(?:Magistrate\s+)?Judge\s+(?!orders?\b|ordered\b)[^:]{2,60}:\s*"   # D. Mass.: "Judge X: "
    r"|^\s*/{2,}\s*"                              # D.N.H.: "///MEMORANDUM ORDER"
    r"|^\s*\(\s*text[-\s]only\s*\)\s*"            # D. Minn.: "(Text-Only) ORDER/NOTICE"
    r"|^\s*EO:\s*"                                # D. Haw.: "EO: ORDER"
    r"|^\s*\*?\s*amended\s+by\s+\(\s*doc\.?\s*\d+\s*\)\s*",   # D. Ariz.: "*AMENDED by (Doc. 50 ) ORDER"
    re.I,
)
_REMOVED = re.compile(r"^\s*(?:This entry has been removed from the docket|ENTERED IN ERROR)", re.I)

# The naive test, Corey's five words anywhere: reported beside the real one, never used.
NAIVE = re.compile(r"\b(?:orders?|ordered|opinions?|judgments?|mandate|notice\s+of\s+appeal)\b", re.I)

# The words a head may carry before its document type, up to three of them. A CLOSED list
# (Corey, 2026-12-16): a text opening on any other word is unheaded, so a party's "PROPOSED
# ORDER" never flags, and a form goes in only by a ruling and a re-test.
HEAD_MODIFIERS = (
    r"minute", r"electronic", r"text(?:[-\s]only)?", r"oral", r"paperless", r"scheduling",
    r"briefing", r"court", r"clerk'?s?", r"motion", r"so", r"final", r"amended", r"corrected",
    r"usca",
    r"endorsed", r"judge", r"memorandum(?:[-\s]+decision)?(?:\s*(?:and|&))?",
    r"decision\s+(?:and|&)", r"per\s+curiam",
)
# The document types a head ends on. The last four are whole forms the D0 of 2026-09-29
# named as known misses (the Ninth Circuit's FILED ORDER and FILED OPINION, the Second
# Circuit's SUMMARY ORDER); no row held on 2026-12-16 opens with one.
HEAD_TYPES = (
    r"orders?", r"ordered", r"opinion", r"judgment", r"mandate",
    r"summary\s+order", r"temporary\s+restraining\s+order", r"filed\s+(?:order|opinion)",
)
_NOA = r"(?:amended\s+)?notice\s+of\s+(?:civil\s+|criminal\s+|interlocutory\s+|cross[-\s]?)?appeal\b"
HEAD = re.compile(
    r"^(?:(?:(?:" + "|".join(HEAD_MODIFIERS) + r")\s+){0,3}(?:" + "|".join(HEAD_TYPES) + r")\b"
    r"|" + _NOA + r"|per\s+curiam\b)",
    re.I,
)
NOA_HEAD = re.compile("^" + _NOA, re.I)
# A self-executing notice or stipulation of voluntary dismissal ends a case without an
# order, so it flags as a notice of appeal does; a motion to dismiss does not.
DISMISSAL_HEAD = re.compile(
    r"^(?:joint\s+)?(?:notice|stipulation)\s+(?:of|for)\s+(?:voluntary\s+)?dismissal\b", re.I)
PROCEDURAL = re.compile(
    r"pro\s+hac\s+vice|\bappear(?:ance)?s?\b|leave\s+to\s+appear|\bwithdraw"
    r"|\bextension\b|extend(?:ing|ed)?\s+(?:the\s+)?(?:time|deadline)|enlarge"
    r"|briefing\s+(?:schedule|order)|accepted\s+for\s+filing|\bis\s+accepted\b"
    r"|separate\s+(?:appellee\s+)?briefs?|paper\s+copies|\bamicus\b|\bamici\b"
    r"|excess\s+pages|additional\s+pages|leave\s+to\s+file|\bexpedite"
    r"|standing\s+order|personal\s+devices|\bseal(?:ed|ing)?\b|transcript|mediation"
    r"|\bhearing\s+(?:set|reset|scheduled|continued)|status\s+(?:report|conference)"
    r"|set/reset|deadlines?\b|\bscheduling\b|clarification|intervene|intervention|reassign"
    r"|establishing\s+procedures|meet\s+and\s+confer|double-spaced"
    # widened 2026-12-16: five subjects the D0 of that day labelled procedural throughout
    r"|supplemental\s+authority|judicial\s+notice|\bextends\s+(?:the\s+)?(?:time|deadline)"
    r"|supplemental\s+briefs?|\badmits\s+attorney",
    re.I,
)
PROTECT = re.compile(
    r"injunct|enjoin|restraining|\bstay(?:s|ed|ing)?\b|dismiss|judgment|vacat|remand"
    r"|certiorari|rehearing|en\s+banc|consolidat|\btransfer|merits|mandate|affirm|revers"
    r"|summary\s+disposition|declar(?:ed|atory)|\bvoid\b|contempt|\babeyance\b",
    re.I,
)
# A summary-judgment motion's name protects nothing (Corey, 2026-12-16): it is masked before
# PROTECT reads the text, and only an order deciding that motion keeps it (SJ_DECIDED).
SJ_NAME = re.compile(
    r"(?:cross[-\s]?)?motions?\s+for\s+(?:partial\s+)?summary\s+judgment"
    r"|summary[-\s]judgment\s+motions?|(?:for|of)\s+(?:partial\s+)?summary\s+judgment\b",
    re.I,
)
SJ_DECIDED = re.compile(
    # a ruling verb whose next motion is the summary-judgment motion, with no scheduling,
    # extension, amicus, briefing or leave subject between them ("allowing" is D. Mass.'s)
    r"\b(?:grant|deny|denie|allow)\w*"
    r"(?:(?!motion|extension|amicus|amici|schedul|expedit|brief|leave)[^.;]){0,80}?"
    r"(?:cross[-\s]?)?motions?\s+for\s+(?:partial\s+)?summary\s+judgment"
    # the motion named, then ruled on in the same sentence
    r"|summary\s+judgment\b[^.;]{0,120}?\b(?:is|are|be)\s+(?:hereby\s+)?(?:granted|denied|allowed)\b"
    # a head that names the order as on, resolving or deciding the motions
    r"|^(?:\S+\s+){0,4}?(?:on|resolving|deciding)\s+(?:the\s+)?(?:\S+\s+){0,2}?"
    r"(?:cross[-\s]?)?motions?\s+for\s+(?:partial\s+)?summary\s+judgment",
    re.I,
)
DISPO = re.compile(
    r"""\b(?:application|motion|request|petition)s?\s+(?:for\s+(?:an?\s+)?)?
          (?:(?:administrative|emergency)\s+)?
          (?:stay|writ\s+of\s+certiorari|certiorari|rehearing(?:\s+en\s+banc)?|injunction)\b
          [^.;]{0,80}?\b(?:is\s+|was\s+|are\s+|were\s+|has\s+been\s+)?(?:granted|denied|dismissed|vacated)\b
      | \bcertiorari\b[^.;]{0,80}?\b(?:filed|docketed|granted|denied)\b
      | \bpetition\s+for\s+(?:a\s+)?writ\s+of\s+certiorari\b
      | \bsupreme\s+court\b[^.;]{0,160}?\b(?:granted|denied|docketed)\b
    """,
    re.I | re.X,
)
SHORT = 60  # a description this short is a PACER short form, e.g. "Order filed"
_STOP = {"order", "on", "for", "to", "and", "the", "of", "filed", "court", "a", "an"}
# A bare short form's words are all of these: its head says nothing of what it does. They are
# the head's own words, less the ones that name a subject ("scheduling", "briefing",
# "restraining"), and the fillers of a docket's short forms ("not on motion", "entered").
_HEAD_WORDS = {"order", "orders", "ordered", "opinion", "judgment", "mandate", "filed", "entered",
               "so", "court", "judge", "endorsed", "clerk", "clerks", "s", "minute", "electronic",
               "text", "only", "oral", "paperless", "final", "amended", "corrected", "usca",
               "memorandum",
               "decision", "per", "curiam", "summary", "motion", "entry", "not", "on", "and",
               "the", "a", "an"}


def norm(desc: str | None) -> str:
    d = (desc or "").strip()
    prev = None
    while prev != d:
        prev = d
        d = _LEAD.sub("", d, count=1).strip()
    return d


def naive(desc: str | None) -> bool:
    return bool(NAIVE.search(desc or ""))


def protected(n: str) -> bool:
    """A protected operative term in the normalised text, read past any summary-judgment
    motion's name, which only an order deciding that motion keeps."""
    if SJ_DECIDED.search(n):
        return True
    return bool(PROTECT.search(SJ_NAME.sub(" ", n)))


def _headed(desc: str | None) -> bool:
    """HEAD then TRIM: an order-type head, not a procedural subject; or a notice of appeal
    or of voluntary dismissal, never trimmed."""
    d = desc or ""
    if _REMOVED.match(d):
        return False
    n = norm(d)
    if NOA_HEAD.match(n) or DISMISSAL_HEAD.match(n):
        return True
    if not HEAD.match(n):
        return False
    return not (PROCEDURAL.search(n) and not protected(n))


def order_like_text(desc: str | None) -> bool:
    """The test on one description, before short-form resolution."""
    d = desc or ""
    if _REMOVED.match(d):
        return False
    return _headed(d) or bool(DISPO.search(norm(d)))


def entry_token(url: str | None) -> str | None:
    """The docket entry number (district) or document id (appellate) in a CourtListener
    document_url -- the only entry-number signal the table has."""
    m = re.search(r"/docket/\d+/([^/]+)/", url or "")
    return m.group(1) if m else None


def is_short(desc: str | None) -> bool:
    return len(norm(desc)) <= SHORT


def is_bare(desc: str | None) -> bool:
    """A short form whose words are all head words: "Order", "Order filed", "SO ORDERED",
    "Endorsed Order - not on motion"."""
    words = re.findall(r"[a-z]+", norm(desc).lower())
    return is_short(desc) and bool(words) and all(w in _HEAD_WORDS for w in words)


def twins(row: dict, docket_rows: list[dict]) -> list[dict]:
    """A short-form row's long-form twins on its own docket: the rows on its entry number
    that are themselves orders; or, with no entry number, the same-day order-headed rows
    carrying every content word of the short form. A bare short form has no content words,
    so only an entry-number twin reads it."""
    if not is_short(row["description"]):
        return []
    tok = entry_token(row.get("document_url"))
    if tok is None and is_bare(row["description"]):
        return []
    words = [w for w in re.findall(r"[a-z]+", (row["description"] or "").lower())
             if w not in _STOP and len(w) > 2]
    out = []
    for o in docket_rows:
        if o is row or is_short(o["description"]):
            continue
        if tok is not None:
            if entry_token(o.get("document_url")) == tok and HEAD.match(norm(o["description"])):
                out.append(o)
        elif (o["entry_at"] == row["entry_at"] and HEAD.match(norm(o["description"]))
              and words and all(w in (o["description"] or "").lower() for w in words)):
            out.append(o)
    return out


def classify(row: dict, docket_rows: list[dict]) -> str | None:
    """None when the row does not flag; "flag" when it does; "unreadable" when it flags
    as a short form with no order twin to read it."""
    if not order_like_text(row["description"]):
        return None
    sib = twins(row, docket_rows)
    if sib:
        return "flag" if any(order_like_text(s["description"]) for s in sib) else None
    return "unreadable" if is_short(row["description"]) else "flag"


# --------------------------------------------------------------------------- #
# The readings, off docs/gates.yaml
# --------------------------------------------------------------------------- #
def load_gates(path: Path | None = None) -> list[dict]:
    return yaml.safe_load((path or GATES_PATH).read_text(encoding="utf-8"))


def _iso(v) -> str | None:
    """A YAML date arrives as a date under safe_load and as a string when quoted."""
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v
    return None


def listed_gates(gates: list[dict]) -> list[dict]:
    """The authored, unfalsified gates that list a docket: the ones a flag can reach."""
    return [g for g in gates
            if g.get("kind") == "authored" and g.get("status") != "falsified"
            and g.get("record_instruments")]


def reading_problems(gates: list[dict]) -> list[str]:
    """What is wrong with the readings. assert-gates refuses the same shapes (exit 3);
    this is the Python side's own guard, so the audit never reads a watermark it
    cannot trust."""
    out = []
    for g in gates:
        if not isinstance(g, dict):
            continue
        rr = g.get("record_read")
        listed = [str(c) for c in (g.get("record_instruments") or [])]
        if rr is None:
            if listed:
                out.append(f"{g.get('id')}: lists {', '.join(listed)} and carries no record_read")
            continue
        if not isinstance(rr, list):
            out.append(f"{g.get('id')}: record_read must be a list")
            continue
        seen = collections.Counter()
        # A copy's order may sit on another reading of this gate (count-once, 2026-12-16):
        # every verdict the gate's readings give, and every id they fold.
        gate_verdicts, gate_folded = {}, set()
        for r in rr:
            if isinstance(r, dict):
                if isinstance(r.get("verdicts"), dict):
                    gate_verdicts.update({str(k): val for k, val in r["verdicts"].items()})
                if isinstance(r.get("counts_once"), dict):
                    gate_folded |= {str(k) for k in r["counts_once"]}
        for i, r in enumerate(rr):
            at = f"{g.get('id')}: record_read[{i}]"
            if not isinstance(r, dict):
                out.append(f"{at}: not a mapping")
                continue
            extra = set(r) - READING_KEYS
            missing = READING_KEYS - OPTIONAL_READING_KEYS - set(r)
            if extra:
                out.append(f"{at}: unknown keys {sorted(extra)}")
            if missing:
                out.append(f"{at}: missing {sorted(missing)}")
            d = str(r.get("docket", ""))
            seen[d] += 1
            if d not in listed:
                out.append(f"{at}: docket {d} is not in record_instruments")
            if _iso(r.get("read_on")) is None or _iso(r.get("through_entry_at")) is None:
                out.append(f"{at}: read_on and through_entry_at must be YYYY-MM-DD")
            if not isinstance(r.get("through_entry_id"), int) or r.get("through_entry_id") < 0:
                out.append(f"{at}: through_entry_id must be a non-negative integer")
            v = r.get("verdicts") or {}
            if not isinstance(v, dict):
                out.append(f"{at}: verdicts must be a mapping of entry id to verdict")
            else:
                for k, val in v.items():
                    if not re.fullmatch(r"\d+", str(k)) or val not in VERDICTS:
                        out.append(f"{at}: verdict {k}: {val!r} (entry ids map to "
                                   f"{' | '.join(VERDICTS)})")
                out += counts_once_problems(at, v, r.get("counts_once"),
                                            gate_verdicts, gate_folded)
        for d in listed:
            if seen[d] != 1:
                out.append(f"{g.get('id')}: listed docket {d} has {seen[d]} readings (expect 1)")
    return out


def counts_once_problems(at: str, verdicts: dict, pairs, gate_verdicts: dict | None = None,
                         gate_folded: set | None = None) -> list[str]:
    """What is wrong with a reading's `counts_once`: each folded entry's id maps to its
    order's id; the folded entry carries a verdict on this reading, and the order the same
    verdict on this reading or on another of the gate's (`gate_verdicts`, every verdict the
    gate's readings give); and no order is itself folded into another, on any of the gate's
    readings (`gate_folded`), so a pair never chains. With no gate given, the reading
    stands alone."""
    if pairs is None:
        return []
    if not isinstance(pairs, dict):
        return [f"{at}: counts_once must map a folded entry's id to its order's"]
    given = {str(k): val for k, val in verdicts.items()}
    anywhere = {**{str(k): val for k, val in (gate_verdicts or {}).items()}, **given}
    folded = {str(x) for x in pairs} | {str(x) for x in (gate_folded or set())}
    out = []
    for k, j in pairs.items():
        k, j = str(k), str(j)
        if not (re.fullmatch(r"\d+", k) and re.fullmatch(r"\d+", j)) or k == j:
            out.append(f"{at}: counts_once {k}: {j} (two different entry ids)")
        elif k not in given:
            out.append(f"{at}: counts_once {k}: {j} names an id with no verdict on this reading")
        elif j not in anywhere:
            out.append(f"{at}: counts_once {k}: {j} names an id with no verdict on this gate's "
                       f"readings")
        elif given[k] != anywhere[j]:
            out.append(f"{at}: counts_once {k}: {j} pairs {given[k]} with {anywhere[j]} "
                       f"(a folded entry takes its order's verdict)")
        elif j in folded:
            out.append(f"{at}: counts_once {k}: {j} chains through {j}, itself folded")
    return out


def readings(gates: list[dict]) -> list[dict]:
    """One row per (gate, listed docket): the watermark a flag is measured from."""
    out = []
    for g in listed_gates(gates):
        by_docket = {str(r["docket"]): r for r in g.get("record_read") or []}
        for c in g["record_instruments"]:
            r = by_docket[str(c)]
            out.append({"gate": g["id"], "docket": str(c), "read_on": _iso(r["read_on"]),
                        "through_entry_id": int(r["through_entry_id"]),
                        "through_entry_at": _iso(r["through_entry_at"]),
                        "verdicts": {int(k): v for k, v in (r.get("verdicts") or {}).items()},
                        "counts_once": {int(k): int(j)
                                        for k, j in (r.get("counts_once") or {}).items()}})
    return out


def reason_readings(seeds: list[dict]) -> list[dict]:
    """One row per docket cleared by a no-claim-order reason: watched from its read-through
    date (Corey, 2026-09-29)."""
    out = []
    for s in seeds or []:
        gc = s.get("gate_coverage") if isinstance(s, dict) else None
        if isinstance(gc, dict) and gc.get("unlisted") == "no-claim-order" and s.get("case_id"):
            d = _iso(gc.get("read_through"))
            if d:
                v = gc.get("verdicts") or {}
                out.append({"gate": "gate_coverage: no-claim-order", "docket": str(s["case_id"]),
                            "read_on": d, "through_entry_id": None, "through_entry_at": d,
                            "verdicts": {int(k): x for k, x in v.items()} if isinstance(v, dict) else {},
                            "reason": True, "ruled": gc.get("ruled")})
    return out


def load_seeds(path: Path | None = None) -> list[dict]:
    doc = yaml.safe_load((path or ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"))
    return (doc.get("litigation") or {}).get("seed_cases") or []


def tally(gates: list[dict], seeds: list[dict] | None = None, *, after: int | None = None,
          through: int | None = None) -> collections.Counter:
    """The measurement: verdicts recorded on every reading of every gate, and on every
    no-claim-order reason, a same-day mandate or another docket's copy counted once with
    its order. The folded entries are counted apart, under COUNTED_ONCE, which is no
    verdict class. `after` and `through` bound the entry ids counted (`periods` below)."""
    def inside(k) -> bool:
        if after is None and through is None:
            return True
        k = int(k)
        return (after is None or k > after) and (through is None or k <= through)

    c = collections.Counter()
    for g in gates:
        for r in (g.get("record_read") or []) if isinstance(g, dict) else []:
            folded = {str(k) for k in (r.get("counts_once") or {})}
            for k, v in (r.get("verdicts") or {}).items():
                if not inside(k):
                    continue
                if str(k) in folded:
                    c[COUNTED_ONCE] += 1
                else:
                    c[v] += 1
    for r in reason_readings(seeds or []):
        for k, v in r["verdicts"].items():
            if inside(k):
                c[v] += 1
    return c


def closed_digest(gates: list[dict], seeds: list[dict] | None = None) -> str:
    """A sha256 over every verdict at or below PERIOD_START_ID, one line per verdict with its
    entry id, its class and the order it counts once with, sorted: the closed period's
    verdicts as the register holds them now."""
    lines = []
    for g in gates:
        for r in (g.get("record_read") or []) if isinstance(g, dict) else []:
            pairs = {str(k): str(j) for k, j in (r.get("counts_once") or {}).items()}
            for k, v in (r.get("verdicts") or {}).items():
                if int(k) <= PERIOD_START_ID:
                    lines.append(f"{int(k)} {v} {pairs.get(str(k), '-')}")
    for r in reason_readings(seeds or []):
        for k, v in r["verdicts"].items():
            if int(k) <= PERIOD_START_ID:
                lines.append(f"{int(k)} {v} -")
    return hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()


def periods(gates: list[dict], seeds: list[dict] | None = None
            ) -> tuple[collections.Counter, collections.Counter]:
    """The widened test's period so far, the verdicts on entries above PERIOD_START_ID; and
    V4's closed period as the register reads it now, the verdicts at or below it."""
    return (tally(gates, seeds, after=PERIOD_START_ID),
            tally(gates, seeds, through=PERIOD_START_ID))


# --------------------------------------------------------------------------- #
# Flags against the held entries
# --------------------------------------------------------------------------- #
def fetch_rows(conn, dockets: list[str]) -> dict[str, list[dict]]:
    """Every held entry of the listed dockets. All of a docket's rows, not only those
    above its watermark: a short form's readable twin may sit below it."""
    if not dockets:
        return {}
    marks = ",".join("?" for _ in dockets)
    rows = conn.execute(
        "SELECT id, case_id, entry_at, description, document_url FROM case_entries "
        f"WHERE case_id IN ({marks}) ORDER BY id", tuple(dockets)).fetchall()
    out: dict[str, list[dict]] = {d: [] for d in dockets}
    for r in rows:
        out[str(r["case_id"])].append({k: r[k] for k in
                                       ("id", "case_id", "entry_at", "description", "document_url")})
    return out


def flags(read: list[dict], rows_by_docket: dict[str, list[dict]]) -> list[dict]:
    """Per reading: the held MAX(id) and MAX(entry_at), and the flagged and naive rows
    above its watermark. Pure, over rows handed in, so the suite never reads live data."""
    out = []
    for r in read:
        rows = rows_by_docket.get(r["docket"], [])
        if r.get("reason"):   # a no-claim-order docket: entries FILED after the date
            above = [x for x in rows if (x["entry_at"] or "")[:10] > r["through_entry_at"]]
        else:
            above = [x for x in rows if x["id"] > r["through_entry_id"]]
        flagged = []
        for x in above:
            kind = classify(x, rows)
            if kind:
                flagged.append({**x, "kind": kind})
        max_id = max((x["id"] for x in rows), default=None)
        out.append({**r, "held": len(rows), "max_id": max_id,
                    "max_entry_at": max(((x["entry_at"] or "")[:10] for x in rows), default=None),
                    "above": len(above), "flagged": flagged,
                    "naive": sum(1 for x in above if naive(x["description"])),
                    # A watermark above everything held suppresses every flag on the
                    # docket, and a hand-edited number can be a typo or a paste from
                    # another docket: say so rather than stay quiet.
                    "ahead": (not r.get("reason")) and r["through_entry_id"] > (max_id or 0)})
    return out


def report_lines(result: list[dict], counts: collections.Counter,
                 closed: collections.Counter | None = None, digest: str | None = None) -> list[str]:
    """Section 9's body, as coverage_audit prints it. `counts` is the widened test's period;
    `closed`, the register's verdicts at or below PERIOD_START_ID, is checked against
    OLD_TEST_FINAL, and `digest`, their closed_digest(), against OLD_TEST_DIGEST."""
    nflag = sum(len(r["flagged"]) for r in result)
    nnaive = sum(r["naive"] for r in result)
    nlisted = sum(1 for r in result if not r.get("reason"))
    lines = [f"  [9] RECHECK FLAGS -- order-like entries on watched dockets: {nflag} on "
             f"{sum(1 for r in result if r['flagged'])} of {len(result)} ({nlisted} listed, "
             f"above a gate's reading; {len(result) - nlisted} by no-claim-order read-through "
             f"date)  (a report, not an alarm; the naive count beside it: {nnaive})"]
    got = sum(counts[v] for v in VERDICTS)
    distinct = got - counts["duplicate"]
    lines.append(f"      the widened test's period, above entry id {PERIOD_START_ID} (from "
                 f"{PERIOD_START}): verdicts so far: {got} ({counts['operative']} operative, "
                 f"{counts['noise']} noise, {counts['missed']} missed, {counts['duplicate']} "
                 f"duplicate, {counts['unread']} unread), {counts[COUNTED_ONCE]} same-day "
                 f"mandate(s) or copies counted once with their orders; {distinct} distinct, "
                 f"{counts['noise']} of them noise. The ruled bar, not yet in force: 0 "
                 f"missed and at most 1/3 noise, over {VERDICTS_NEEDED}+ distinct verdicts "
                 f"and through {PERIOD_END}.")
    old = OLD_TEST_FINAL
    lines.append(f"      V4's final reading, its period closed {PERIOD_START} at entry id "
                 f"{PERIOD_START_ID}: {old['operative'] + old['noise'] + old['missed'] + old['unread']} "
                 f"distinct verdicts ({old['operative']} operative, {old['noise']} noise, "
                 f"{old['missed']} missed), {old['duplicate']} duplicate, {old[COUNTED_ONCE]} "
                 f"counted once; inconclusive, below {VERDICTS_NEEDED} distinct.")
    moved = [] if closed is None else [
        f"{k} {closed[k]} (closed at {old.get(k, 0)})" for k in (*VERDICTS, COUNTED_ONCE)
        if closed[k] != old.get(k, 0)]
    if moved or (digest is not None and digest != OLD_TEST_DIGEST):
        now = ", ".join(moved) if moved else "the closed totals, with a verdict or a pair changed"
        lines.append(f"        THE CLOSED PERIOD'S VERDICTS MOVED: at or below entry id "
                     f"{PERIOD_START_ID} the register now reads {now}. The closed line stands, "
                     f"and a person reads the change.")
    # UNREAD IS OPEN (ruled 2026-09-29), whatever the watermark: every one prints.
    for r in result:
        for k, v in sorted((r.get("verdicts") or {}).items()):
            if v == "unread":
                lines.append(f"      UNREAD, STILL OPEN: {k} on {r['docket']} ({r['gate']}) -- "
                             f"give a verdict once its text is read")
    for r in result:
        if r.get("reason"):
            lines.append(f"      {r['gate']} / {r['docket']}: read through {r['through_entry_at']} "
                         f"({r.get('ruled')}); watched by filing date; {r['above']} filed after, "
                         f"{len(r['flagged'])} flagged, {r['naive']} naive")
        else:
            lines.append(f"      {r['gate']} / {r['docket']}: read {r['read_on']} through id "
                         f"{r['through_entry_id']} ({r['through_entry_at']}); held max id "
                         f"{r['max_id']}; {r['above']} above, {len(r['flagged'])} flagged, "
                         f"{r['naive']} naive")
        if r.get("reason") and r["flagged"]:
            lines.append("        THE NO-CLAIM-ORDER REASON NEEDS RE-RULING: an order-like entry "
                         "was filed after its read-through date")
        if r.get("ahead"):
            lines.append(f"        WATERMARK AHEAD OF THE RECORD: through id {r['through_entry_id']} > "
                         f"held max {r['max_id']}; no entry on this docket can flag until it is fixed")
        for x in r["flagged"]:
            tag = "UNREADABLE " if x["kind"] == "unreadable" else ""
            given = r.get("verdicts", {}).get(x["id"])
            lines.append(f"        FLAG {tag}{x['id']:<7} {(x['entry_at'] or '')[:10]}  "
                         f"{' '.join((x['description'] or '').split())[:120]}"
                         + (f"  [verdict: {given}]" if given else ""))
    return lines


def posted_ids(text: str) -> set[int]:
    """Entry ids already posted, from the markers every flag comment carries."""
    out = set()
    for m in MARKER.finditer(text or ""):
        out |= {int(t) for t in re.findall(r"\d+", m.group(1))}
    return out


def comment_body(result: list[dict], already: set[int], run_url: str = "") -> str | None:
    """The standing issue's comment for flags not yet posted, or None when there are
    none. Worded as a flag, not a failure (Corey, 2026-09-29)."""
    new = [(r, x) for r in result for x in r["flagged"] if x["id"] not in already]
    if not new:
        return None
    ids = sorted({x["id"] for _, x in new})
    where = []
    if any(not r.get("reason") for r, _ in new):
        where.append("on a docket a gate lists, above its last reading")
    if any(r.get("reason") for r, _ in new):
        where.append("on a docket cleared by a no-claim-order reason, filed after its "
                     "read-through date")
    out = ["cc @CSU-J3", "",
           f"**Recheck flag** -- {len(ids)} new order-like "
           f"{'entry' if len(ids) == 1 else 'entries'} {' and '.join(where)}. A flag asks for "
           "a read; it is not a failure, and it never turns a run red.", ""]
    if run_url:
        out += [f"Run: {run_url}", ""]
    reasons = sorted({r["docket"] for r, _ in new if r.get("reason")})
    if reasons:
        out += [f"**The no-claim-order reason on {', '.join(reasons)} needs re-ruling:** an "
                "order-like entry was filed after its read-through date. Read it, then list the "
                "docket on the gate it bears on or record a new read-through date.", ""]
    out += ["| entry | filed | gate | docket | text |", "|---|---|---|---|---|"]
    pending = 0
    for r, x in new:
        text = " ".join((x["description"] or "").split()).replace("|", "/")[:220]
        tag = " (short form: content only in the PDF)" if x["kind"] == "unreadable" else ""
        given = (r.get("verdicts") or {}).get(x["id"])
        if given:
            tag += f" **[verdict recorded: {given}]**"
        else:
            pending += 1
        out.append(f"| {x['id']} | {(x['entry_at'] or '')[:10]} | `{r['gate']}` | "
                   f"[{r['docket']}]({COURTLISTENER_DOCKET.format(r['docket'])}) | {text}{tag} |")
    if pending:
        out += ["", "Reply with a verdict per entry not marked recorded -- **operative**, "
                "**noise**, **duplicate** (the same order or notice held as a second row) or "
                "**unread** (open until its text is read) -- and any operative entry the flags "
                "missed. The verdicts are the measurement: they go on the gate's `record_read` "
                "when its reading moves, or on the no-claim-order reason's `verdicts`, beside "
                "those already given (`python -m tools.recheck_flags --fragment`)."]
    else:
        out += ["", "Every entry above already carries a recorded verdict; nothing is asked."]
    out += ["", f"<!-- recheck-flags: {','.join(map(str, ids))} -->"]
    return "\n".join(out) + "\n"


def fragment(result: list[dict]) -> str:
    """A reading's YAML, per listed docket, for a person to fill in and commit: the held
    MAX(id) and MAX(entry_at) now, and the flagged ids above the current watermark, each
    awaiting a verdict. The audit never writes it."""
    out = [f"# recheck_flags --fragment: the held record now. Read each docket against its "
           f"gate's claim, give each flagged id a verdict, record any unflagged operative "
           f"entry as missed, then replace the gate's record_read item. The verdicts it "
           f"already carries are kept: they accumulate."]
    for r in result:
        if r.get("reason"):
            out.append(f"# {r['docket']}: cleared by a no-claim-order reason read through "
                       f"{r['through_entry_at']}. "
                       + (f"{len(r['flagged'])} flag(s) filed after it: re-rule the reason "
                          f"(list the docket, or a new read_through on its seed), and record "
                          f"each flag's verdict on the reason:"
                          if r["flagged"] else "Nothing filed after it flags."))
            if r["flagged"]:
                prior = r.get("verdicts") or {}
                out.append("#   gate_coverage.verdicts:")
                out += [f"#     {k}: {v}" for k, v in sorted(prior.items())]
                out += [f"#     {x['id']}: {SLOT}    # {(x['entry_at'] or '')[:10]} "
                        f"{' '.join((x['description'] or '').split())[:70]}"
                        for x in r["flagged"] if x["id"] not in prior]
            continue
        out += [f"# {r['gate']}", f"  - docket: \"{r['docket']}\"",
                "    read_on: YYYY-MM-DD",
                f"    through_entry_id: {r['max_id'] if r['max_id'] is not None else 0}",
                f"    through_entry_at: {r['max_entry_at'] or 'YYYY-MM-DD'}"]
        prior = r.get("verdicts") or {}
        new = [x for x in r["flagged"] if x["id"] not in prior]
        if prior or new:
            out.append("    verdicts:")
            out += [f"      {k}: {v}" + ("    # STILL OPEN: replace once its text is read"
                                             if v == "unread" else "")
                    for k, v in sorted(prior.items())]
            out += [f"      {x['id']}: {SLOT}    # {(x['entry_at'] or '')[:10]} "
                    f"{' '.join((x['description'] or '').split())[:80]}" for x in new]
        else:
            out.append("    verdicts: {}")
        # The pairs ride on the reading with its verdicts, so a moved reading keeps them.
        pairs = r.get("counts_once") or {}
        if pairs:
            out.append("    counts_once:")
            out += [f"      {k}: {j}" for k, j in sorted(pairs.items())]
    return "\n".join(out) + "\n"


def compute(conn, gates: list[dict], seeds: list[dict] | None = None) -> list[dict]:
    problems = reading_problems(gates)
    if problems:
        raise ValueError("docs/gates.yaml record_read is malformed: " + "; ".join(problems))
    read = readings(gates) + reason_readings(load_seeds() if seeds is None else seeds)
    return flags(read, fetch_rows(conn, sorted({r["docket"] for r in read})))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--fragment", action="store_true")
    ap.add_argument("--comment-body", metavar="FILE")
    ap.add_argument("--posted", metavar="FILE", help="text holding the flag markers already posted")
    ap.add_argument("--run-url", default="")
    args = ap.parse_args(argv)

    import config
    import db
    config.load_env()
    gates = load_gates()
    conn = db.connect()
    try:
        result = compute(conn, gates)
    finally:
        conn.close()

    if args.fragment:
        sys.stdout.write(fragment(result))
    elif args.comment_body:
        already = set()
        if args.posted and Path(args.posted).exists():
            already = posted_ids(Path(args.posted).read_text(encoding="utf-8"))
        body = comment_body(result, already, args.run_url)
        target = Path(args.comment_body)
        if body is None:
            target.write_bytes(b"")
            print("recheck_flags: no new flags")
        else:
            target.write_bytes(body.encode("utf-8"))
            print(f"recheck_flags: {len(posted_ids(body))} new flag(s) written to {target}")
    else:
        seeds = load_seeds()
        current, closed = periods(gates, seeds)
        print("\n".join(report_lines(result, current, closed, closed_digest(gates, seeds))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
