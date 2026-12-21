"""Offline tests for the UW tracker scraper (handoff 4a).

Parse a trimmed fixture -- no network. Guards: correct docket/court/court_id
extraction, the appealed/circuit row (Wisconsin -> ca7, NO wiwd), the Georgia
double, an unmapped court warning without crashing, and byte-for-byte determinism
across two runs (the empty-diff proof). Run:  pytest tests/test_tracker_uw.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from collectors import tracker_uw as t  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "uw_tracker.html"


def _rows():
    return t.parse_table(FIXTURE.read_text(encoding="utf-8"))


def _by_state(rows, state):
    return next(r for r in rows if r["state"] == state)


def test_row_count_and_sort():
    rows = _rows()
    assert len(rows) == 4
    # sorted by (state, docket_number)
    assert [r["state"] for r in rows] == ["Colorado", "Georgia (1)", "Georgia (2)", "Wisconsin"]


def test_plain_district_row():
    r = _by_state(_rows(), "Colorado")
    assert r["docket_number"] == "1:25-cv-03967"
    assert r["court"] == "District of Colorado"
    assert r["court_id"] == "cod"
    assert r["caption"] == "United States v. Colorado"
    assert r["category"] == "voter-data"


def test_appealed_circuit_row_is_ca7_not_wiwd():
    # The one trap: Wisconsin is appealed, so the current docket is the 7th Circuit,
    # not the district. A wrong/missing court_id would silently skip the case.
    r = _by_state(_rows(), "Wisconsin")
    assert r["court"] == "Seventh Circuit"
    assert r["docket_number"] == "26-2217"
    assert r["court_id"] == "ca7"
    assert r["court_id"] != "wiwd"


def test_georgia_double():
    rows = _rows()
    g1, g2 = _by_state(rows, "Georgia (1)"), _by_state(rows, "Georgia (2)")
    assert (g1["docket_number"], g1["court_id"]) == ("5:25-cv-00548", "gamd")
    assert (g2["docket_number"], g2["court_id"]) == ("1:26-cv-00485", "gand")
    # Provisional caption strips the footnote marker; both resolve to Georgia.
    assert g1["caption"] == g2["caption"] == "United States v. Georgia"


def test_notes_compose_and_link_text():
    # Notes are the B2 framing; anchor text in a cell is captured, NBSP cells dropped.
    g1 = _by_state(_rows(), "Georgia (1)")
    assert g1["notes"].startswith("Claims: Civil Rights Act 1960")
    assert "Key decisions: District court's 1/23/26 venue dismissal." in g1["notes"]


def test_unmapped_court_warns_not_crashes(capsys):
    html = """
    <table><thead><tr>
      <th>State</th><th>Complaint Filed</th><th>Current Federal Court</th>
      <th>Current Case Number</th><th>Current Judge(s)</th><th>Claims</th>
      <th>Status</th><th>Notable Upcoming Hearings</th><th>Key Decisions</th>
    </tr></thead><tbody><tr>
      <td><strong>Testland</strong></td><td>1/1/2026</td><td>District of Nowhere</td>
      <td>1:99-cv-00001</td><td>Doe</td><td>Civil Rights Act 1960</td>
      <td>Pending</td><td>&nbsp;</td><td>&nbsp;</td>
    </tr></tbody></table>
    """
    rows = t.parse_table(html)
    assert len(rows) == 1
    assert rows[0]["court_id"] is None            # emitted, not dropped
    assert "unmapped court" in capsys.readouterr().err


def test_deterministic_serialization(tmp_path):
    rows = _rows()
    out = tmp_path / "doj_cases.json"
    a = t.write_artifact(rows, str(out))
    b = t.write_artifact(t.parse_table(FIXTURE.read_text(encoding="utf-8")), str(out))
    assert a == b                                  # byte-identical across two runs
    assert out.read_text(encoding="utf-8") == a
    assert a.endswith("\n") and "\r" not in a      # LF, no wall-clock timestamp field
    # object keys are sorted (caption before state, etc.)
    assert a.index('"caption"') < a.index('"court"') < a.index('"state"')


def test_every_court_id_is_lowercase_slug():
    # Guards against a stray typo in the verified map (all CL ids are lowercase slugs).
    import re
    for name, cid in t.COURT_IDS.items():
        assert re.fullmatch(r"[a-z0-9]+", cid), f"{name} -> {cid!r} is not a slug"


# --- a page without the suit table (Corey, 2026-12-11 and 2026-12-20) ----------
# Seven misses from 11-28 to 12-12 raised "suit table not found" on a fast success-status
# reply, and no log named it. fetch_rows prints the reply's status, size, content type and
# title, scrubbed, and fetches once more after RETRY_DELAY_S. Since 2026-12-20 two misses,
# whatever met them, return no rows and the last miss's line, and raise nothing.

MISS = ("<html><head><title>Just a moment...</title></head>"
        "<body><p>Checking your browser</p></body></html>")


class _Resp:
    def __init__(self, html: str, status: int = 200,
                 ctype: str = "text/html; charset=UTF-8"):
        self.text = html
        self.content = html.encode("utf-8")
        self.status_code = status
        self.headers = {"content-type": ctype} if ctype else {}


def _getter(*pages):
    calls = []

    def get(url, headers=None):
        calls.append((url, headers))
        page = pages[len(calls) - 1]
        if isinstance(page, BaseException):
            raise page
        return page
    return get, calls


def _attempt_lines(err: str) -> list[str]:
    return [ln for ln in err.splitlines() if ln.startswith("tracker_uw: attempt")]


def test_a_missed_table_is_named_and_fetched_again(capsys):
    get, calls = _getter(_Resp(MISS), _Resp(FIXTURE.read_text(encoding="utf-8")))
    slept = []
    rows, miss = t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert rows == _rows() and miss == ""
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    assert calls[0] == ("https://tracker.example/doj", {"User-Agent": t.USER_AGENT})
    [line] = _attempt_lines(capsys.readouterr().err)
    assert line == (
        f"tracker_uw: attempt 1 of 2 met HTTP 200, {len(MISS.encode())} bytes, content-type "
        "\"text/html; charset=UTF-8\", title \"Just a moment...\"; suit table not found "
        "(no table header contains 'Current Case Number'); fetching again in 60s")


def test_two_misses_return_no_rows_after_one_wait(capsys):
    empty = "<html><body>empty</body></html>"
    get, calls = _getter(_Resp(MISS), _Resp(empty, ctype=""))
    slept = []
    rows, miss = t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert rows == []
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    first, second = _attempt_lines(capsys.readouterr().err)
    assert first.startswith("tracker_uw: attempt 1 of 2 met HTTP 200,")
    assert first.endswith("; fetching again in 60s")
    assert second.startswith(f"tracker_uw: attempt 2 of 2 met HTTP 200, {len(empty)} bytes, "
                             "content-type (none), title (none); suit table not found")
    assert "fetching again" not in second
    assert miss == second


def test_a_first_read_neither_waits_nor_prints(capsys):
    get, calls = _getter(_Resp(FIXTURE.read_text(encoding="utf-8")))
    slept = []
    assert t.fetch_rows("u", get=get, sleep=slept.append) == (_rows(), "")
    assert slept == [] and len(calls) == 1
    assert _attempt_lines(capsys.readouterr().err) == []


def test_a_layout_change_is_named_and_fetched_again_too(capsys):
    page = "<table><thead><tr><th>Current Case Number</th></tr></thead></table>"
    get, calls = _getter(_Resp(page), _Resp(page))
    slept = []
    rows, miss = t.fetch_rows("u", get=get, sleep=slept.append)
    assert rows == [] and "tracker layout changed: missing columns" in miss
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    assert len(_attempt_lines(capsys.readouterr().err)) == 2


def test_a_table_with_no_rows_is_a_miss(capsys):
    """A suit table that parses to no row would write an empty artifact, and litigation
    would read no tracker case. It reads as a miss and keeps the prior artifact."""
    page = ("<table><thead><tr><th>State</th><th>Current Federal Court</th>"
            "<th>Current Case Number</th></tr></thead><tbody></tbody></table>")
    assert t.parse_table(page) == []
    get, calls = _getter(_Resp(page), _Resp(page))
    rows, miss = t.fetch_rows("u", get=get, sleep=lambda s: None)
    assert rows == [] and miss.endswith("; parsed 0 rows")
    assert len(calls) == 2
    capsys.readouterr()


def test_an_error_status_is_a_miss_and_is_fetched_again(capsys):
    import common
    forbidden = common.HttpError(403, "https://tracker.example/doj", "forbidden")
    get, calls = _getter(forbidden, forbidden)
    slept = []
    rows, miss = t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert rows == []
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    first, second = _attempt_lines(capsys.readouterr().err)
    assert first == ("tracker_uw: attempt 1 of 2 raised HttpError: HTTP 403 for "
                     "https://tracker.example/doj: forbidden; fetching again in 60s")
    assert miss == second == ("tracker_uw: attempt 2 of 2 raised HttpError: HTTP 403 for "
                              "https://tracker.example/doj: forbidden")


def test_a_fetch_that_raises_with_no_reply_is_a_miss_and_then_a_parse_reads(capsys):
    get, calls = _getter(ConnectionError("Connection reset by peer"),
                         _Resp(FIXTURE.read_text(encoding="utf-8")))
    assert t.fetch_rows("u", get=get, sleep=lambda s: None) == (_rows(), "")
    [line] = _attempt_lines(capsys.readouterr().err)
    assert line == ("tracker_uw: attempt 1 of 2 raised ConnectionError: Connection reset by "
                    "peer; fetching again in 60s")


REJECTED = "<!-- the parser rejects this page -->"


def _rejecting_parser(monkeypatch):
    """bs4's own ParserRejectedMarkup, raised on a page carrying REJECTED; every other page
    goes to the real parser. Which markup html.parser rejects moves with CPython: `<![n]>`
    raised it under 3.12.10 and parsed under 3.12.16, so ci 50871727639 (2026-12-21) went
    red on a precondition that held on the workstation. The stand-in reads tracker_uw's
    handling and never the parser's."""
    from bs4 import BeautifulSoup
    from bs4.exceptions import ParserRejectedMarkup

    def parse(markup, *args, **kwargs):
        if REJECTED in markup:
            raise ParserRejectedMarkup("The markup you provided was rejected by the parser. "
                                       "Trying a different parser or a different encoding may help.")
        return BeautifulSoup(markup, *args, **kwargs)
    monkeypatch.setattr(t, "BeautifulSoup", parse)


def test_markup_the_parser_rejects_is_a_miss_with_its_title_unreadable(monkeypatch, capsys):
    """bs4 raises ParserRejectedMarkup where html.parser gives up on a page (OWED since
    2026-12-13). It is a miss like any other, and the title is read with the same parser."""
    _rejecting_parser(monkeypatch)
    page = f"<html><head><title>One moment, please...</title></head><body>{REJECTED}x</body></html>"
    get, calls = _getter(_Resp(page), _Resp(page))
    rows, miss = t.fetch_rows("u", get=get, sleep=lambda s: None)
    assert rows == [] and len(calls) == 2
    assert ", title (unreadable); ParserRejectedMarkup: The markup you provided was rejected" in miss
    assert len(_attempt_lines(capsys.readouterr().err)) == 2


def test_a_miss_then_an_error_status_names_each_on_its_own_line(capsys):
    """An HttpError's message ends in the reply's body, escaped onto its one line (Corey,
    2026-12-21). Each miss prints one line, so no line of the page's, `</html>` among them,
    reaches the log as a line of its own."""
    import common
    page = "<!DOCTYPE html>\n<html lang=\"en-US\">\n<head><title>Just a moment...</title>\n</html>"
    forbidden = common.HttpError(403, "https://tracker.example/doj", page)
    get, calls = _getter(_Resp(MISS), forbidden)
    slept = []
    rows, miss = t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert rows == []
    assert miss == ("tracker_uw: attempt 2 of 2 raised HttpError: HTTP 403 for "
                    "https://tracker.example/doj: <!DOCTYPE html>\\n<html lang=\"en-US\">\\n"
                    "<head><title>Just a moment...</title>\\n</html>")
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    err = capsys.readouterr().err
    assert _attempt_lines(err)[1] == miss and len(_attempt_lines(err)) == 2
    assert [line for line in err.splitlines() if "</html>" in line] == [miss]


def test_a_planted_workflow_command_prints_one_line_with_its_escape(capsys):
    """Corey, 2026-12-13: the title and the content type are the server's text, and a
    line that starts with `::` is a workflow command to the runner. A `\\n::error::` planted
    in both prints as one attempt line holding the escape twice, and no line starts `::`."""
    plant = "\n::error::planted"
    page = (f"<html><head><title>Just a moment...{plant}</title></head>"
            "<body><p>Checking your browser</p></body></html>")
    get, _ = _getter(_Resp(page, ctype=f"text/html{plant}"),
                     _Resp(FIXTURE.read_text(encoding="utf-8")))
    assert t.fetch_rows("u", get=get, sleep=lambda s: None) == (_rows(), "")
    lines = capsys.readouterr().err.splitlines()
    [line] = [ln for ln in lines if "::error::" in ln]
    assert line.startswith("tracker_uw: attempt 1 of 2 met HTTP 200")
    assert line.count("\\n::error::planted") == 2
    assert not any(ln.lstrip().startswith("::") for ln in lines)


def test_a_second_fetchs_error_body_reaches_its_line_escaped(capsys):
    """The body behind an error status is the server's text too, and it ends the miss's
    line, which the run's row carries: ESC, the bidi override and the newline print escaped
    on that one line (Corey, 2026-12-21)."""
    import common
    forbidden = common.HttpError(403, "https://tracker.example/doj",
                                 "\x1b[31mDenied\u202e\n</html>")
    get, _ = _getter(_Resp(MISS), forbidden)
    rows, miss = t.fetch_rows("https://tracker.example/doj", get=get, sleep=lambda s: None)
    assert rows == []
    assert miss.endswith("raised HttpError: HTTP 403 for https://tracker.example/doj: "
                         "\\x1b[31mDenied\\u202e\\n</html>")
    err = capsys.readouterr().err
    assert "\x1b" not in miss + err and "\u202e" not in miss + err
    assert len(_attempt_lines(err)) == 2 and "\n</html>" not in err


def test_a_layout_change_line_scrubs_the_servers_headers(capsys, monkeypatch):
    """parse_table's message for a changed layout carries the page's header cells. The
    attempt line scrubs it like the title."""
    import pytest
    secret = "planted-token-value-xyz"
    monkeypatch.setenv("COURTLISTENER_TOKEN", secret)
    page = ("<table><thead><tr><th>Current Case Number</th>"
            f"<th>See https://x.example/p?key={secret}</th><th>{secret}</th></tr></thead></table>")
    get, _ = _getter(_Resp(page), _Resp(page))
    rows, miss = t.fetch_rows("u", get=get, sleep=lambda s: None)
    assert rows == [] and secret not in miss and "?key" not in miss
    lines = _attempt_lines(capsys.readouterr().err)
    assert len(lines) == 2
    assert all(secret not in ln and "?key" not in ln for ln in lines)
    assert all("tracker layout changed: missing columns" in ln for ln in lines)


def test_the_line_is_scrubbed(capsys, monkeypatch):
    """The title is the server's text. A credential in the env never prints, and a URL in
    the title loses its query string."""
    secret = "s3cr3t-value-for-the-test"
    monkeypatch.setenv("CONGRESS_API_KEY", secret)
    page = (f"<html><head><title>{secret} see https://x.example/p?api_key={secret}&a=1"
            "</title></head><body></body></html>")
    get, _ = _getter(_Resp(page, ctype=f"text/html; note={secret}"), _Resp(page))
    rows, miss = t.fetch_rows("u", get=get, sleep=lambda s: None)
    assert rows == [] and secret not in miss
    err = capsys.readouterr().err
    assert secret not in err
    assert "?api_key" not in err
    assert "[redacted] see https://x.example/p" in err


# --- main(): a miss keeps the prior artifact and reads green; every run writes its row ---
# (Corey, 2026-12-20). 50232689427 and three later runs met this page on both fetches: HTTP
# 200, about 12,250 bytes of text/html titled "One moment, please...". Each went red on
# tracker_uw, and litigation ran on the prior artifact.

BOT_CHECK = ("<!DOCTYPE html><html lang=\"en-US\"><head><title>One moment, please...</title>"
             "</head><body><p>Please wait while your request is being verified...</p>"
             "</body></html>")
TOKEN = "FIXTURETOKEN-tracker-0123456789abcdef"


def _main_rows(path):
    import sqlite3
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT run_id, channel, class, evidence FROM channel_runs "
                         "ORDER BY channel, class").fetchall()
    finally:
        c.close()


def _main(tmp_path, monkeypatch, *pages, prior=True):
    """main() on a fixture database and a fixture artifact: no `.env`, no network, no
    Turso. Returns its exit, the database's path and the artifact's path."""
    import common
    import db
    dbpath = str(tmp_path / "t.db")
    db.init_db(dbpath, schema=str(REPO / "schema.sql"))
    artifact = tmp_path / "doj_cases.json"
    if prior:
        artifact.write_bytes(t.serialize(_rows()).encode("utf-8"))
    get, calls = _getter(*pages)
    real_connect = db.connect
    # A write to the default relative path lands here, never on the repo's artifact.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(t, "ARTIFACT_PATH", str(artifact))
    monkeypatch.setattr(t.config, "load_env", lambda *a, **k: None)
    monkeypatch.setattr(t, "tracker_url", lambda *a, **k: "https://tracker.example/doj")
    monkeypatch.setattr(common, "http_get_response", get)
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    monkeypatch.setattr(t.db, "connect", lambda *a, **k: real_connect(dbpath))
    monkeypatch.setenv("GITHUB_RUN_ID", "50232689427")
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    return t.main(), dbpath, artifact, calls


def test_the_bot_check_page_on_both_fetches_keeps_the_prior_artifact_and_reads_green(
        tmp_path, monkeypatch, capsys):
    import run_signals
    code, dbpath, artifact, calls = _main(tmp_path, monkeypatch, _Resp(BOT_CHECK), _Resp(BOT_CHECK))
    assert code == 0 and len(calls) == 2
    assert artifact.read_bytes() == t.serialize(_rows()).encode("utf-8")      # untouched
    miss = (f"attempt 2 of 2 met HTTP 200, {len(BOT_CHECK)} bytes, content-type "
            "\"text/html; charset=UTF-8\", title \"One moment, please...\"; suit table not "
            "found (no table header contains 'Current Case Number')")
    assert _main_rows(dbpath) == [("50232689427", "tracker_uw", run_signals.UNPARSED, miss)]
    assert run_signals.UNPARSED not in run_signals.LOUD
    out = capsys.readouterr().out
    assert f"tracker_uw: no parse on 2 fetches; the prior artifact stands, 4 cases in {artifact}" in out


@pytest.mark.parametrize("page, rejected", [
    (_Resp(BOT_CHECK.replace("One moment, please...", "Just a moment...")), False),  # another title
    (_Resp(BOT_CHECK.replace("<title>One moment, please...</title>", "")), False),   # no title
    (_Resp(f"<html><body>{REJECTED}x</body></html>"), True),         # markup the parser rejects
    (_Resp("<html><body>Service Unavailable</body></html>", status=503), False),
])
def test_any_page_that_yields_no_parse_reads_the_same_whatever_it_says(tmp_path, monkeypatch, capsys,
                                                                       page, rejected):
    """The rule reads the parse and never the page's title, which is the site's prose."""
    import run_signals
    if rejected:
        _rejecting_parser(monkeypatch)
    code, dbpath, artifact, _ = _main(tmp_path, monkeypatch, page, page)
    assert code == 0
    assert artifact.read_bytes() == t.serialize(_rows()).encode("utf-8")
    [(_, channel, cls, evidence)] = _main_rows(dbpath)
    assert (channel, cls) == ("tracker_uw", run_signals.UNPARSED)
    assert evidence.startswith(f"attempt 2 of 2 met HTTP {page.status_code}")
    capsys.readouterr()


def test_an_error_status_and_a_raised_fetch_read_the_same_way(tmp_path, monkeypatch, capsys):
    import common
    import run_signals
    forbidden = common.HttpError(403, "https://tracker.example/doj", "forbidden")
    code, dbpath, artifact, calls = _main(
        tmp_path, monkeypatch, forbidden, ConnectionError("Connection reset by peer"))
    assert code == 0 and len(calls) == 2
    assert artifact.read_bytes() == t.serialize(_rows()).encode("utf-8")
    assert _main_rows(dbpath) == [("50232689427", "tracker_uw", run_signals.UNPARSED,
                                   "attempt 2 of 2 raised ConnectionError: Connection reset by peer")]
    capsys.readouterr()


def test_a_miss_then_a_parse_writes_the_artifact_and_an_ok_row(tmp_path, monkeypatch, capsys):
    import run_signals
    code, dbpath, artifact, calls = _main(
        tmp_path, monkeypatch, _Resp(BOT_CHECK), _Resp(FIXTURE.read_text(encoding="utf-8")),
        prior=False)
    assert code == 0 and len(calls) == 2
    assert artifact.read_text(encoding="utf-8") == t.serialize(_rows())
    assert _main_rows(dbpath) == [("50232689427", "tracker_uw", run_signals.OK, "parsed 4 cases")]
    assert f"wrote 4 cases to {artifact} (4 resolvable, 0 unmapped)" in capsys.readouterr().out


def test_no_prior_artifact_is_said_and_the_run_still_reads_green(tmp_path, monkeypatch, capsys):
    code, dbpath, artifact, _ = _main(tmp_path, monkeypatch, _Resp(BOT_CHECK), _Resp(BOT_CHECK),
                                      prior=False)
    assert code == 0 and not artifact.exists()
    assert (f"tracker_uw: no parse on 2 fetches; no prior artifact at {artifact}; litigation "
            "runs on the config seeds alone") in capsys.readouterr().out


def test_a_database_it_cannot_open_leaves_the_artifact_and_exits_0(tmp_path, monkeypatch, capsys):
    """The Verdict reads a run with no tracker_uw row red as unrecorded, so the run needs
    no exit of its own; the parse this run made still reaches the artifact."""
    code, dbpath, artifact, _ = _main(tmp_path, monkeypatch,
                                      _Resp(FIXTURE.read_text(encoding="utf-8")), prior=False)
    assert code == 0 and _main_rows(dbpath)                   # the fixture database wrote

    def refused(*a, **k):
        raise ConnectionError(f"Hrana: http error: connect refused token={TOKEN}")

    import common
    get, _ = _getter(_Resp(FIXTURE.read_text(encoding="utf-8")))
    monkeypatch.setattr(common, "http_get_response", get)
    monkeypatch.setenv("TURSO_AUTH_TOKEN", TOKEN)
    monkeypatch.setattr(t.db, "connect", refused)
    artifact.unlink()
    capsys.readouterr()
    assert t.main() == 0
    assert artifact.read_text(encoding="utf-8") == t.serialize(_rows())
    err = capsys.readouterr().err
    assert ("tracker_uw: could not open the database to record this run; the verdict step "
            "will read it as unrecorded") in err
    assert TOKEN not in err


def test_a_raise_outside_the_fetch_writes_a_failed_row_and_exits_non_zero(tmp_path, monkeypatch, capsys):
    """run_signals.guarded runs main(), as it runs every channel's: a raise past the fetch,
    a write of the artifact that fails among them, leaves a `failed` row and the exit."""
    import run_signals
    _main(tmp_path, monkeypatch, _Resp(FIXTURE.read_text(encoding="utf-8")), prior=False)
    dbpath = str(tmp_path / "t.db")
    import common
    get, _ = _getter(_Resp(FIXTURE.read_text(encoding="utf-8")))
    monkeypatch.setattr(common, "http_get_response", get)
    monkeypatch.setenv("GITHUB_RUN_ID", "50232689428")
    monkeypatch.setattr(t, "write_artifact", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        run_signals.guarded("tracker_uw", t.main)
    # The failed row alone: an `ok` row for a parse that never reached the artifact would
    # hold the lane's receipt fresh.
    assert [r for r in _main_rows(dbpath) if r[0] == "50232689428"] == [
        ("50232689428", "tracker_uw", run_signals.FAILED, "OSError: disk full")]
    capsys.readouterr()


@pytest.mark.parametrize("prior", ["null", "0", "true"])
def test_a_prior_artifact_with_no_length_still_reads_green_on_a_miss(tmp_path, monkeypatch, capsys, prior):
    import run_signals
    (tmp_path / "doj_cases.json").write_text(prior, encoding="utf-8")
    code, dbpath, artifact, _ = _main(tmp_path, monkeypatch, _Resp(BOT_CHECK), _Resp(BOT_CHECK),
                                      prior=False)
    assert code == 0 and artifact.read_text(encoding="utf-8") == prior
    assert [r[2] for r in _main_rows(dbpath)] == [run_signals.UNPARSED]
    assert (f"no parse on 2 fetches; the prior artifact at {artifact} does not read "
            "(TypeError)") in capsys.readouterr().out


def test_every_fetch_sends_psephos_own_user_agent_and_nothing_else(capsys):
    """The ruling: no User-Agent but psephos's own, on the second fetch as on the first,
    and no other header that dresses the request as a browser."""
    assert t.USER_AGENT == "psephos/0.1 (+https://github.com/CSU-J3/psephos)"
    get, calls = _getter(_Resp(BOT_CHECK), _Resp(BOT_CHECK))
    t.fetch_rows("https://tracker.example/doj", get=get, sleep=lambda s: None)
    assert calls == [("https://tracker.example/doj",
                      {"User-Agent": "psephos/0.1 (+https://github.com/CSU-J3/psephos)"})] * 2
    capsys.readouterr()


def test_a_transport_failure_through_common_names_its_cause(monkeypatch, capsys):
    """common._get retries a transport failure and raises RetriesExhausted chained to it,
    whose message names no cause. The miss's line carries the cause (the review of this
    unit, 2026-12-21)."""
    import common
    import requests
    sent = []

    def timeout(url, **k):
        sent.append(url)
        raise requests.exceptions.ReadTimeout(
            "HTTPSConnectionPool(host='tracker.example', port=443): Read timed out. (read timeout=30)")

    monkeypatch.setattr(common.requests, "get", timeout)
    monkeypatch.setattr(common.time, "sleep", lambda s: None)
    rows, miss = t.fetch_rows("https://tracker.example/doj", sleep=lambda s: None)
    assert rows == [] and len(sent) == 2 * common.MAX_RETRIES
    assert miss == (f"tracker_uw: attempt 2 of 2 raised RetriesExhausted: GET failed after "
                    f"{common.MAX_RETRIES} attempts: https://tracker.example/doj (ReadTimeout: "
                    "HTTPSConnectionPool(host='tracker.example', port=443): Read timed out. "
                    "(read timeout=30))")
    assert _attempt_lines(capsys.readouterr().err)[0].endswith("(read timeout=30)); fetching again in 60s")


if __name__ == "__main__":
    for fn in [test_row_count_and_sort, test_plain_district_row,
               test_appealed_circuit_row_is_ca7_not_wiwd, test_georgia_double,
               test_notes_compose_and_link_text, test_every_court_id_is_lowercase_slug]:
        fn()
    print("ok")
