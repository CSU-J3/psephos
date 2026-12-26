"""What the scheduled lanes did since the last session: every collect, audit, dom-checks and
ci run with its conclusion, every new comment on the standing issues, and tracker_uw's
attempt lines in the green collect runs, the reds first (Corey, 2026-10-05). The
session-open ritual's one command (CLAUDE.md, docs/status.md): run it before anything else
and report what it prints first.

Why it exists: the 2026-10-04 06:17Z slot's collect run (37201585654) went red at 12:23Z
and commented on "collect red", and no session read it until Corey's screenshot the next
day. The session open then listed collect runs only to gate its pushes, with --limit 1 to
3, and the red was never in view.

    python -m tools.lanes_since [--since ISO-8601]

--since defaults to the newest commit on origin/main that is not the cron's `data:` commit:
the last session's push (run `git fetch` first). Read-only; needs `gh`, signed in.
Exits 1 when any run since is not green, a standing issue has a new comment, or a lane's
listing was cut, so the reading cannot pass for quiet.

EVERY RUN SINCE --since, AND A CUT IS SAID (the cron-lag plan, Corey, 2026-12-26). Until
then each lane was read with `gh run list --limit 100`, and collect passes 100 runs in 25
days: after the 10-05 to 12-11 gap the reading began at 11-14 with no word of the cut.
Each lane is now read off the REST list filtered on `created`, every page, slurped into one
array. GitHub serves at most 1,000 runs to a query so filtered, so a lane whose pages hold
fewer runs than its `total_count`, or hold 1,000, prints a `limit reached` line in the
reading's first lines and exits 1, whether or not `total_count` itself caps.

THE STAMP GOES INTO THE URL IN UTC, WITH A Z. `git log --format=%cI` writes the push in the
committer's zone, `-07:00` or `+00:00`. An unencoded `+` in a query string reads as a
space, so --since is normalized to `YYYY-MM-DDTHH:MM:SSZ` before it is quoted into the
URL; the run list is filtered again on `createdAt` here, at the stamp's own instant.

TRACKER_UW'S ATTEMPT LINES (Corey, 2026-12-13, built 2026-12-26). A tracker miss a green
run absorbs prints only in that run's log, which no lane reads: a miss the second fetch
cleared, or one both fetches met with the prior artifact left standing, which stays green
as ruled 2026-12-20. Each green collect run's log is fetched once, and its attempt lines
print under the run with the run's `no parse on N fetches` line as written; a run with
attempt lines and no such line cleared on its last attempt. A log that cannot be fetched
prints `log unread` with the reason, and the reading goes on. The section changes no exit
code. Cost: one `gh run view --log` per green collect run since --since, 1.0s to 2.1s and
58 KB to 67 KB each (52 read 2026-12-26), so a session opening on three runs pays about 4s.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone

REPO = "CSU-J3/psephos"
WORKFLOWS = ("collect.yml", "audit.yml", "dom-checks.yml", "ci.yml")
STANDING = ("collect red", "recheck flags")
SERVE_CAP = 1000          # GitHub serves at most this many runs to a `created`-filtered list
ATTEMPT = re.compile(r"tracker_uw: attempt \d+ of \d+[^\r\n]*")
NO_PARSE = re.compile(r"tracker_uw: no parse on \d+ fetches;[^\r\n]*")


def _run(args: list[str]) -> str:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def gh_json(args: list[str]):
    return json.loads(_run(["gh", *args]) or "null")


def gh_text(args: list[str]) -> str:
    return _run(["gh", *args])


def when(stamp: str) -> datetime:
    """An ISO 8601 stamp as an instant, compared as one whatever zone it was written in;
    a stamp with no zone is read as UTC."""
    t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def utc_z(t: datetime) -> str:
    """The instant as `YYYY-MM-DDTHH:MM:SSZ`, the one shape that goes into a URL."""
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_since(run=_run) -> str:
    """The newest commit on origin/main that the cron did not write."""
    return run(["git", "log", "origin/main", "--invert-grep", "--grep=^data:", "-1", "--format=%cI"]).strip()


def runs_url(wf: str, since: datetime) -> str:
    return f"repos/{REPO}/actions/workflows/{wf}/runs?created=%3E%3D{utc_z(since)}&per_page=100"


def lane_runs(wf: str, since: datetime, gh) -> tuple[list[dict], int, int]:
    """Every run of one lane created at or after `since`, read off every page, the
    `total_count` its first page reports, and how many runs the pages served."""
    pages = gh(["api", "--paginate", "--slurp", runs_url(wf, since)]) or []
    total = pages[0].get("total_count", 0) if pages else 0
    rows = [r for page in pages for r in (page.get("workflow_runs") or [])]
    out = [{"databaseId": r["id"], "status": r.get("status"), "conclusion": r.get("conclusion") or "",
            "createdAt": r["created_at"], "event": r.get("event"), "displayTitle": r.get("display_title", ""),
            "workflow": wf}
           for r in rows if when(r["created_at"]) >= since]
    return out, total, len(rows)


def runs_since(since: datetime, gh=gh_json) -> tuple[list[dict], list[tuple[str, int, int]]]:
    """Every lane's runs since, oldest first, and the lanes whose listing was cut: (workflow,
    runs served, total_count)."""
    out, cut = [], []
    for wf in WORKFLOWS:
        rows, total, served = lane_runs(wf, since, gh)
        out += rows
        if served < total or served >= SERVE_CAP:
            cut.append((wf, served, total))
    return sorted(out, key=lambda r: when(r["createdAt"])), cut


def comments_since(since: datetime, gh=gh_json) -> list[dict]:
    issues = gh(["issue", "list", "--state", "all", "--limit", "200", "--json", "number,title,state"]) or []
    out = []
    for issue in issues:
        if issue["title"] not in STANDING:
            continue
        comments = (gh(["issue", "view", str(issue["number"]), "--json", "comments"]) or {}).get("comments") or []
        out += [{"issue": issue["number"], "title": issue["title"], "state": issue["state"], **c}
                for c in comments if when(c["createdAt"]) >= since]
    return sorted(out, key=lambda c: when(c["createdAt"]))


def green(r: dict) -> bool:
    return r.get("status") == "completed" and r.get("conclusion") == "success"


def _unique(found: list[str]) -> list[str]:
    seen, out = set(), []
    for f in found:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def attempts_since(runs: list[dict], gh=gh_text) -> list[dict]:
    """tracker_uw's attempt lines in each green collect run, read off its log. One entry per
    run that carries any, or whose log could not be read."""
    out = []
    for r in runs:
        if r["workflow"] != "collect.yml" or not green(r):
            continue
        try:
            text = gh(["run", "view", str(r["databaseId"]), "-R", REPO, "--log"])
        except (subprocess.CalledProcessError, OSError) as e:
            reason = (getattr(e, "stderr", None) or str(e)).strip().splitlines()
            out.append({"run": r, "unread": reason[-1] if reason else type(e).__name__})
            continue
        lines = _unique(ATTEMPT.findall(text))
        if lines:
            outcome = _unique(NO_PARSE.findall(text))
            out.append({"run": r, "attempts": lines, "outcome": outcome})
    return out


def report(since: str, runs: list[dict], comments: list[dict], cut=(), attempts=()) -> tuple[str, int]:
    """The reading, the cuts and reds first, and its exit code."""
    red = [r for r in runs if r.get("status") == "completed" and not green(r)]
    open_ = [r for r in runs if r.get("status") != "completed"]
    lines = [f"lanes since {since}: {len(runs)} run(s), {len(red)} not green, {len(open_)} still running; "
             f"{len(comments)} new comment(s) on the standing issues"]
    for wf, served, total in cut:
        lines.append(f"  limit reached: read {served} of {total} {wf} runs since {since}")
    for r in red:
        lines.append(f"  RED   {r['createdAt']}  {r['workflow']:15} {r['conclusion']:9} run {r['databaseId']}  {r['displayTitle']}")
    for c in comments:
        first = (c.get("body") or "").strip().splitlines()
        lines.append(f"  NEW   {c['createdAt']}  #{c['issue']} {c['title']} ({c['state'].lower()}), "
                     f"{(c.get('author') or {}).get('login', '?')}: {first[0][:120] if first else ''}")
    if attempts:
        seen = sum("attempts" in a for a in attempts)
        lines.append(f"  tracker_uw attempt lines in {seen} green collect run(s), "
                     f"{len(attempts) - seen} log(s) unread:")
        for a in attempts:
            r = a["run"]
            head = f"    run {r['databaseId']}  {r['createdAt']}  {r['displayTitle']}"
            if "unread" in a:
                lines.append(f"{head}: log unread ({a['unread']})")
                continue
            lines.append(f"{head}: " + ("; ".join(a["outcome"]) if a["outcome"] else "cleared on its last attempt"))
            lines += [f"      {ln[:220]}" for ln in a["attempts"]]
    for r in runs:
        mark = "ok   " if green(r) else ("run  " if r.get("status") != "completed" else "red  ")
        lines.append(f"  {mark} {r['createdAt']}  {r['workflow']:15} {r.get('conclusion') or r.get('status'):9} "
                     f"run {r['databaseId']}  {r['displayTitle']}")
    return "\n".join(lines), (1 if red or comments or cut else 0)


def main(argv=None) -> int:
    # A ci title is a free-text commit subject, and a tracker page title is the server's:
    # a character outside a cp1252 console must print escaped, never end the reading.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    argv = list(sys.argv[1:] if argv is None else argv)
    since = argv[argv.index("--since") + 1] if "--since" in argv else default_since()
    runs, cut = runs_since(when(since))
    text, code = report(since, runs, comments_since(when(since)), cut, attempts_since(runs))
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
