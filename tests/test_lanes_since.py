"""tools/lanes_since.py: the session-open reading of the scheduled lanes (Corey, 2026-10-05).

`gh` is faked: each case hands the tool the pages `gh api --paginate --slurp` would return
for a lane's run list, the JSON `gh issue list` and `gh issue view` would return, and the
text `gh run view --log` would print, the 2026-10-04 06:17Z red among them."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools import lanes_since as L  # noqa: E402


def run(rid, status, conclusion, created, title, event="schedule"):
    """One run as the REST list returns it."""
    return {"id": rid, "status": status, "conclusion": conclusion, "created_at": created,
            "event": event, "display_title": title}


RUNS = {
    "collect.yml": [
        run(37218252141, "completed", "success", "2026-10-04T16:50:30Z", "collect 17 12 * * *"),
        run(37201585654, "completed", "failure", "2026-10-04T12:17:20Z", "collect 17 6 * * *"),
        run(37154215895, "completed", "success", "2026-10-03T21:11:14Z", "collect 17 18 * * *"),
    ],
    "audit.yml": [run(1, "in_progress", None, "2026-10-05T12:20:20Z", "audit")],
    "dom-checks.yml": [],
    "ci.yml": [],
}
ISSUES = [{"number": 6, "title": "collect red", "state": "OPEN"},
          {"number": 9, "title": "recheck flags", "state": "OPEN"},
          {"number": 1, "title": "coverage audit failed", "state": "OPEN"}]
COMMENTS = {
    6: [{"createdAt": "2026-10-04T12:23:31Z", "author": {"login": "github-actions"}, "body": "cc @CSU-J3\n\n**collect red**"},
        {"createdAt": "2026-09-30T20:08:43Z", "author": {"login": "CSU-J3"}, "body": "older"}],
    9: [],
    1: [{"createdAt": "2026-10-04T13:00:00Z", "author": {"login": "github-actions"}, "body": "not a standing issue here"}],
}


def one_page(rows, total=None):
    return [{"total_count": len(rows) if total is None else total, "workflow_runs": rows}]


def fake_gh(runs=RUNS, issues=ISSUES, comments=COMMENTS, pages=None, calls=None):
    """`pages` maps a workflow to the slurped pages its run list returns; every other lane
    returns its `runs` as one page."""
    pages = pages or {}

    def gh(args):
        if calls is not None:
            calls.append(args)
        if args[:3] == ["api", "--paginate", "--slurp"]:
            wf = args[3].split("/actions/workflows/")[1].split("/")[0]
            return pages[wf] if wf in pages else one_page(runs[wf])
        if args[:2] == ["issue", "list"]:
            return issues
        if args[:2] == ["issue", "view"]:
            return {"comments": comments[int(args[2])]}
        raise AssertionError(args)
    return gh


def fake_logs(logs, calls=None):
    def gh(args):
        assert args[:2] == ["run", "view"] and args[3:] == ["-R", L.REPO, "--log"], args
        if calls is not None:
            calls.append(int(args[2]))
        text = logs[int(args[2])]
        if isinstance(text, Exception):
            raise text
        return text
    return gh


def reading(since, gh=None, logs=None):
    gh = gh or fake_gh()
    runs, cut = L.runs_since(L.when(since), gh)
    attempts = L.attempts_since(runs, logs) if logs is not None else []
    return L.report(since, runs, L.comments_since(L.when(since), gh), cut, attempts)


# The last session's push, as git prints it in Mountain time: 02:25:15Z on 10-04.
SINCE = "2026-10-03T20:25:15-06:00"


def test_since_is_read_in_its_own_zone():
    assert L.when(SINCE) == datetime(2026, 10, 4, 2, 25, 15, tzinfo=timezone.utc)
    assert L.when("2026-10-04T12:17:20Z") == datetime(2026, 10, 4, 12, 17, 20, tzinfo=timezone.utc)
    assert L.when("2026-10-04T12:17:20") == datetime(2026, 10, 4, 12, 17, 20, tzinfo=timezone.utc)   # no zone: UTC


def test_the_since_goes_into_the_url_in_utc_with_a_z():
    """`git log --format=%cI` writes the committer's zone, and an unencoded `+` in a query
    string reads as a space. The same instant written +00:00 and -07:00 reaches every lane's
    URL as one stamp in Z."""
    for since in ("2026-12-26T21:58:54+00:00", "2026-12-26T14:58:54-07:00"):
        calls = []
        L.runs_since(L.when(since), fake_gh(calls=calls))
        urls = [c[3] for c in calls]
        assert [u.split("/actions/workflows/")[1].split("/")[0] for u in urls] == list(L.WORKFLOWS)
        for u in urls:
            assert "created=%3E%3D2026-12-26T21:58:54Z&per_page=100" in u
            assert "+" not in u and "-07:00" not in u


def test_every_lane_run_since_is_listed_in_order_and_none_before():
    runs, cut = L.runs_since(L.when(SINCE), fake_gh())
    assert [r["databaseId"] for r in runs] == [37201585654, 37218252141, 1]
    assert [r["workflow"] for r in runs] == ["collect.yml", "collect.yml", "audit.yml"]
    assert cut == []


def test_every_page_is_read():
    """Two pages slurped into one array: every run on both is read, and a lane whose pages
    hold its whole total_count is no cut."""
    pages = {"collect.yml": [
        {"total_count": 3, "workflow_runs": RUNS["collect.yml"][:2]},
        {"total_count": 3, "workflow_runs": [run(37230000000, "completed", "success", "2026-10-04T22:40:00Z",
                                                 "collect 17 18 * * *")]},
    ]}
    runs, cut = L.runs_since(L.when(SINCE), fake_gh(pages=pages))
    assert [r["databaseId"] for r in runs if r["workflow"] == "collect.yml"] == [37201585654, 37218252141, 37230000000]
    assert cut == []


def test_a_lane_short_of_its_total_count_is_a_cut_said_first_and_exits_1():
    """The cut is the first thing after the header, ahead of the reds, and it turns a reading
    with no other red into exit 1."""
    pages = {"collect.yml": one_page([RUNS["collect.yml"][0]], total=5)}
    quiet = fake_gh(pages=pages, comments={6: [], 9: [], 1: []}, runs={**RUNS, "audit.yml": []})
    text, code = reading(SINCE, quiet)
    assert code == 1
    assert text.splitlines()[1] == f"  limit reached: read 1 of 5 collect.yml runs since {SINCE}"
    with_red = {"collect.yml": one_page(RUNS["collect.yml"][:2], total=5)}
    lines = reading(SINCE, fake_gh(pages=with_red))[0].splitlines()
    assert lines[1] == f"  limit reached: read 2 of 5 collect.yml runs since {SINCE}"
    assert lines[2].startswith("  RED   2026-10-04T12:17:20Z  collect.yml")


def test_a_lane_at_the_serve_cap_is_a_cut_even_when_total_count_caps_too():
    rows = [run(40000000000 + i, "completed", "success", "2026-10-04T16:50:30Z", "ci") for i in range(L.SERVE_CAP)]
    pages = {"ci.yml": [{"total_count": L.SERVE_CAP, "workflow_runs": rows[:600]},
                        {"total_count": L.SERVE_CAP, "workflow_runs": rows[600:]}]}
    runs, cut = L.runs_since(L.when(SINCE), fake_gh(pages=pages))
    assert cut == [("ci.yml", L.SERVE_CAP, L.SERVE_CAP)]


def test_ci_is_one_of_the_lanes_and_its_red_is_read():
    assert L.WORKFLOWS == ("collect.yml", "audit.yml", "dom-checks.yml", "ci.yml")
    ci = {**RUNS, "ci.yml": [run(52014740714, "completed", "failure", "2026-10-04T18:50:00Z", "ci")]}
    text, code = reading(SINCE, fake_gh(runs=ci))
    assert code == 1
    assert any(ln.startswith("  RED   2026-10-04T18:50:00Z  ci.yml") and "run 52014740714" in ln
               for ln in text.splitlines())


def test_only_the_standing_issues_new_comments_are_read():
    comments = L.comments_since(L.when(SINCE), fake_gh())
    assert [(c["issue"], c["createdAt"]) for c in comments] == [(6, "2026-10-04T12:23:31Z")]


def test_the_report_puts_the_red_and_the_new_comment_first_and_exits_1():
    text, code = reading(SINCE)
    lines = text.splitlines()
    assert code == 1
    assert lines[0].startswith(f"lanes since {SINCE}: 3 run(s), 1 not green, 1 still running; 1 new comment(s)")
    assert lines[1].startswith("  RED   2026-10-04T12:17:20Z  collect.yml") and "run 37201585654" in lines[1]
    assert lines[2].startswith("  NEW   2026-10-04T12:23:31Z  #6 collect red (open), github-actions: cc @CSU-J3")
    # A run still going is listed, never counted red.
    assert any(ln.startswith("  run   2026-10-05T12:20:20Z  audit.yml") for ln in lines)


def test_a_new_comment_alone_exits_1():
    green_only = {**RUNS, "collect.yml": [RUNS["collect.yml"][0]], "audit.yml": []}
    text, code = reading(SINCE, fake_gh(runs=green_only))
    assert code == 1 and "0 not green" in text.splitlines()[0]


def test_a_quiet_window_exits_0():
    quiet = {**RUNS, "collect.yml": [RUNS["collect.yml"][0]], "audit.yml": []}
    text, code = reading(SINCE, fake_gh(runs=quiet, comments={6: [], 9: [], 1: []}))
    assert code == 0 and text.splitlines()[0].endswith("0 new comment(s) on the standing issues")


# A green run's log, as `gh run view --log` prints it: job, step, stamp, line.
def log(*lines):
    return "".join(f"collect\tRun collectors\t2026-12-22T13:58:37.1000000Z {ln}\n" for ln in lines)


MISSED = log(
    'tracker_uw: attempt 1 of 2 met HTTP 200, 12276 bytes, content-type "text/html", title "One moment, please..."; '
    "suit table not found (no table header contains 'Current Case Number'); fetching again in 60s",
    'tracker_uw: attempt 2 of 2 met HTTP 200, 12342 bytes, content-type "text/html", title "One moment, please..."; '
    "suit table not found (no table header contains 'Current Case Number')",
    "tracker_uw: no parse on 2 fetches; the prior artifact stands, 32 cases in data/doj_cases.json",
    "litigation: 50 CourtListener request(s) this run",
)
CLEARED = log(
    'tracker_uw: attempt 1 of 2 met HTTP 200, 12301 bytes, content-type "text/html", title "One moment, please..."; '
    "suit table not found (no table header contains 'Current Case Number'); fetching again in 60s",
    "tracker_uw: parsed 32 cases",
)
QUIET_LOG = log("tracker_uw: parsed 32 cases")


def green_runs(*ids):
    return {**RUNS, "audit.yml": [], "collect.yml": [
        run(rid, "completed", "success", f"2026-10-04T1{i}:00:00Z", "collect 17 12 * * *") for i, rid in enumerate(ids)]}


def test_a_green_run_that_missed_both_fetches_prints_its_outcome_as_written():
    gh = fake_gh(runs=green_runs(11, 12), comments={6: [], 9: [], 1: []})
    text, code = reading(SINCE, gh, fake_logs({11: MISSED, 12: QUIET_LOG}))
    lines = text.splitlines()
    i = lines.index("  tracker_uw attempt lines in 1 green collect run(s), 0 log(s) unread:")
    assert lines[i + 1] == ("    run 11  2026-10-04T10:00:00Z  collect 17 12 * * *: tracker_uw: no parse on 2 fetches; "
                            "the prior artifact stands, 32 cases in data/doj_cases.json")
    assert lines[i + 2].startswith("      tracker_uw: attempt 1 of 2 met HTTP 200")
    assert lines[i + 3].startswith("      tracker_uw: attempt 2 of 2 met HTTP 200")
    assert code == 0          # the section changes no exit code: an unparsed run stays green, as ruled


def test_a_miss_the_second_fetch_cleared_is_marked_cleared():
    gh = fake_gh(runs=green_runs(21), comments={6: [], 9: [], 1: []})
    text, _ = reading(SINCE, gh, fake_logs({21: CLEARED}))
    assert "    run 21  2026-10-04T10:00:00Z  collect 17 12 * * *: cleared on its last attempt" in text.splitlines()


def test_a_log_that_cannot_be_read_is_said_and_the_reading_goes_on():
    gh = fake_gh(runs=green_runs(31, 32), comments={6: [], 9: [], 1: []})
    gone = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 410: Gone\n")
    text, code = reading(SINCE, gh, fake_logs({31: gone, 32: MISSED}))
    lines = text.splitlines()
    # The header counts the runs that carry attempt lines apart from the logs it couldn't read.
    assert "  tracker_uw attempt lines in 1 green collect run(s), 1 log(s) unread:" in lines
    assert "    run 31  2026-10-04T10:00:00Z  collect 17 12 * * *: log unread (HTTP 410: Gone)" in lines
    assert any(ln.startswith("    run 32  ") and "no parse on 2 fetches" in ln for ln in lines)
    assert code == 0


def test_only_green_collect_runs_have_their_logs_read():
    """A red collect run, a running audit, and a green audit and ci run: only the green
    collect run's log is fetched."""
    lanes = {**RUNS,
             "audit.yml": RUNS["audit.yml"] + [run(2, "completed", "success", "2026-10-05T05:30:00Z", "audit")],
             "ci.yml": [run(3, "completed", "success", "2026-10-04T18:50:00Z", "ci")]}
    calls = []
    L.attempts_since(L.runs_since(L.when(SINCE), fake_gh(runs=lanes))[0],
                     fake_logs({37218252141: QUIET_LOG}, calls))
    assert calls == [37218252141]


def test_the_run_list_is_slurped_over_every_page():
    """The argument list `lane_runs` hands gh for one lane."""
    seen = []
    L.lane_runs("collect.yml", L.when(SINCE), lambda args: seen.append(args) or [])
    assert seen == [["api", "--paginate", "--slurp",
                     "repos/CSU-J3/psephos/actions/workflows/collect.yml/runs?created=%3E%3D2026-10-04T02:25:15Z&per_page=100"]]


def test_main_reads_every_lane_and_says_the_cut_and_the_attempts_on_a_cp1252_console(monkeypatch):
    """`main` end to end, with only `_run` faked, so the real `gh_json` and `gh_text` defaults
    carry every read. Collect's pages hold 1 of 5 runs, a green one whose log missed both
    fetches, and a ci title carries an arrow a cp1252 console can't encode: the cut prints,
    the attempt section prints, the arrow prints escaped, and the reading exits 1."""
    lanes = {"collect.yml": one_page([RUNS["collect.yml"][0]], total=5),
             "ci.yml": one_page([run(52014740714, "completed", "success", "2026-10-04T18:50:00Z", "fix: a \u2192 b")])}

    def fake_run(args):
        if args[:5] == ["gh", "api", "--paginate", "--slurp", args[4]] and "/workflows/" in args[4]:
            wf = args[4].split("/actions/workflows/")[1].split("/")[0]
            return json.dumps(lanes.get(wf, one_page([])))
        if args[:3] == ["gh", "issue", "list"]:
            return json.dumps(ISSUES)
        if args[:3] == ["gh", "issue", "view"]:
            return json.dumps({"comments": []})
        if args[:3] == ["gh", "run", "view"] and args[-1] == "--log":
            return MISSED
        raise AssertionError(args)
    monkeypatch.setattr(L, "_run", fake_run)
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", console)
    code = L.main(["--since", SINCE])
    console.flush()
    out = raw.getvalue().decode("cp1252")
    assert code == 1
    assert out.splitlines()[1] == f"  limit reached: read 1 of 5 collect.yml runs since {SINCE}"
    assert "  tracker_uw attempt lines in 1 green collect run(s), 0 log(s) unread:" in out.splitlines()
    assert "run 52014740714  fix: a \\u2192 b" in out     # escaped, never an encode error


def test_the_default_since_is_the_newest_commit_the_cron_did_not_write():
    seen = []

    def run_(args):
        seen.append(args)
        return "2026-10-04T20:24:35-06:00\n"
    assert L.default_since(run_) == "2026-10-04T20:24:35-06:00"
    assert seen == [["git", "log", "origin/main", "--invert-grep", "--grep=^data:", "-1", "--format=%cI"]]
