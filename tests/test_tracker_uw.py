"""Offline tests for the UW tracker scraper (handoff 4a).

Parse a trimmed fixture -- no network, no DB. Guards: correct docket/court/court_id
extraction, the appealed/circuit row (Wisconsin -> ca7, NO wiwd), the Georgia
double, an unmapped court warning without crashing, and byte-for-byte determinism
across two runs (the empty-diff proof). Run:  pytest tests/test_tracker_uw.py
"""
from __future__ import annotations

import sys
from pathlib import Path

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


# --- a page without the suit table (Corey, 2026-12-11) ------------------------
# Seven misses from 11-28 to 12-12 raised "suit table not found" on a fast success-status
# reply, and no log named it. fetch_rows prints the reply's status, size, content type and
# title, scrubbed, and fetches once more after RETRY_DELAY_S before it raises.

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
    rows = t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert rows == _rows()
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    assert calls[0] == ("https://tracker.example/doj", {"User-Agent": t.USER_AGENT})
    [line] = _attempt_lines(capsys.readouterr().err)
    assert line == (
        f"tracker_uw: attempt 1 of 2 met HTTP 200, {len(MISS.encode())} bytes, content-type "
        "\"text/html; charset=UTF-8\", title \"Just a moment...\"; suit table not found "
        "(no table header contains 'Current Case Number'); fetching again in 60s")


def test_two_misses_raise_after_one_wait(capsys):
    import pytest
    empty = "<html><body>empty</body></html>"
    get, calls = _getter(_Resp(MISS), _Resp(empty, ctype=""))
    slept = []
    with pytest.raises(RuntimeError, match="^suit table not found"):
        t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    first, second = _attempt_lines(capsys.readouterr().err)
    assert first.startswith("tracker_uw: attempt 1 of 2 met HTTP 200,")
    assert first.endswith("; fetching again in 60s")
    assert second.startswith(f"tracker_uw: attempt 2 of 2 met HTTP 200, {len(empty)} bytes, "
                             "content-type (none), title (none); suit table not found")
    assert "fetching again" not in second


def test_a_first_read_neither_waits_nor_prints(capsys):
    get, calls = _getter(_Resp(FIXTURE.read_text(encoding="utf-8")))
    slept = []
    assert t.fetch_rows("u", get=get, sleep=slept.append) == _rows()
    assert slept == [] and len(calls) == 1
    assert _attempt_lines(capsys.readouterr().err) == []


def test_a_layout_change_is_named_and_fetched_again_too(capsys):
    import pytest
    page = "<table><thead><tr><th>Current Case Number</th></tr></thead></table>"
    get, calls = _getter(_Resp(page), _Resp(page))
    slept = []
    with pytest.raises(RuntimeError, match="^tracker layout changed"):
        t.fetch_rows("u", get=get, sleep=slept.append)
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    assert len(_attempt_lines(capsys.readouterr().err)) == 2


def test_an_error_status_raises_before_any_parse_and_is_not_fetched_again(capsys):
    import pytest
    import common
    get, calls = _getter(common.HttpError(403, "https://tracker.example/doj", "forbidden"))
    slept = []
    with pytest.raises(common.HttpError):
        t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert slept == [] and len(calls) == 1
    assert _attempt_lines(capsys.readouterr().err) == []


def test_a_miss_then_an_error_status_raises_one_line_naming_both(capsys):
    """The Verdict names a failed part by its log's last line, and an HttpError's message
    ends in the reply's body. A miss and then a 403 page raise one line naming both,
    chained to the HttpError, so the last line is not the page's `</html>`."""
    import pytest
    import common
    page = "<!DOCTYPE html>\n<html lang=\"en-US\">\n<head><title>Just a moment...</title>\n</html>"
    forbidden = common.HttpError(403, "https://tracker.example/doj", page)
    get, calls = _getter(_Resp(MISS), forbidden)
    slept = []
    with pytest.raises(RuntimeError) as info:
        t.fetch_rows("https://tracker.example/doj", get=get, sleep=slept.append)
    assert str(info.value) == (
        "suit table not found (no table header contains 'Current Case Number'); attempt 2 "
        "of 2 raised HttpError: HTTP 403 for https://tracker.example/doj: <!DOCTYPE html>")
    assert info.value.__cause__ is forbidden
    assert slept == [t.RETRY_DELAY_S] and len(calls) == 2
    assert len(_attempt_lines(capsys.readouterr().err)) == 1


def test_a_planted_workflow_command_prints_one_line_with_its_escape(capsys):
    """Corey, 2026-12-13: the title and the content type are the server's text, and a
    line that starts with `::` is a workflow command to the runner. A `\\n::error::` planted
    in both prints as one attempt line holding the escape twice, and no line starts `::`."""
    plant = "\n::error::planted"
    page = (f"<html><head><title>Just a moment...{plant}</title></head>"
            "<body><p>Checking your browser</p></body></html>")
    get, _ = _getter(_Resp(page, ctype=f"text/html{plant}"),
                     _Resp(FIXTURE.read_text(encoding="utf-8")))
    assert t.fetch_rows("u", get=get, sleep=lambda s: None) == _rows()
    lines = capsys.readouterr().err.splitlines()
    [line] = [ln for ln in lines if "::error::" in ln]
    assert line.startswith("tracker_uw: attempt 1 of 2 met HTTP 200")
    assert line.count("\\n::error::planted") == 2
    assert not any(ln.lstrip().startswith("::") for ln in lines)


def test_a_second_fetchs_error_body_reaches_the_raise_escaped():
    """The body behind an error status is the server's text too, and its first line ends
    the raised message the Verdict quotes: ESC and the bidi override print escaped."""
    import pytest
    import common
    forbidden = common.HttpError(403, "https://tracker.example/doj",
                                 "\x1b[31mDenied\u202e\n</html>")
    get, _ = _getter(_Resp(MISS), forbidden)
    with pytest.raises(RuntimeError) as info:
        t.fetch_rows("https://tracker.example/doj", get=get, sleep=lambda s: None)
    assert str(info.value).endswith(
        "raised HttpError: HTTP 403 for https://tracker.example/doj: \\x1b[31mDenied\\u202e")
    assert "\x1b" not in str(info.value) and "\u202e" not in str(info.value)


def test_a_layout_change_line_scrubs_the_servers_headers(capsys, monkeypatch):
    """parse_table's message for a changed layout carries the page's header cells. The
    attempt line scrubs it like the title."""
    import pytest
    secret = "planted-token-value-xyz"
    monkeypatch.setenv("COURTLISTENER_TOKEN", secret)
    page = ("<table><thead><tr><th>Current Case Number</th>"
            f"<th>See https://x.example/p?key={secret}</th><th>{secret}</th></tr></thead></table>")
    get, _ = _getter(_Resp(page), _Resp(page))
    with pytest.raises(RuntimeError, match="^tracker layout changed"):
        t.fetch_rows("u", get=get, sleep=lambda s: None)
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
    import pytest
    with pytest.raises(RuntimeError):
        t.fetch_rows("u", get=get, sleep=lambda s: None)
    err = capsys.readouterr().err
    assert secret not in err
    assert "?api_key" not in err
    assert "[redacted] see https://x.example/p" in err


if __name__ == "__main__":
    for fn in [test_row_count_and_sort, test_plain_district_row,
               test_appealed_circuit_row_is_ca7_not_wiwd, test_georgia_double,
               test_notes_compose_and_link_text, test_every_court_id_is_lowercase_slug]:
        fn()
    print("ok")
