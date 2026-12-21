"""Server text psephos prints goes on one line (Corey, 2026-12-21).

The runner splits a step's output at \\n, \\r and \\r\\n and reads a line that opens with
`::`, after leading whitespace, as a workflow command. A body planted with lines opening
`::error::` reaches the 429 dump, HttpError's message and RetriesExhausted's message escaped
onto psephos's own line, and `.body` keeps the raw text for the classifiers. The same holds
for the other messages psephos builds around a server's text: Turso's refusals in
db.BatchError and db.SchemaError, and LegiScan's alert in state.LegiScanError. Offline:
the HTTP calls are faked and nothing sleeps.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
from requests.structures import CaseInsensitiveDict

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import common  # noqa: E402
import db  # noqa: E402
from collectors import state  # noqa: E402
from hrana_fake import _Hrana  # noqa: E402  (Turso's pipeline, played by SQLite)

PLANTED = ("Request was throttled. Rate limit exceeded: 20/min.\n"
           "::error::planted by the server\r"
           "::add-mask::psephos\r\n"
           "\t::warning::indented")
ESCAPED = ("Request was throttled. Rate limit exceeded: 20/min.\\n"
           "::error::planted by the server\\r"
           "::add-mask::psephos\\r\\n"
           "\\t::warning::indented")
URL = "https://api.example/v1/thing"


def _commands(text: str) -> list[str]:
    """The lines of `text` the runner reads as a workflow command: split where
    StreamReader.ReadLine splits, then any line opening with `::` after leading whitespace."""
    return [line for line in re.split(r"\r\n|\r|\n", text) if line.lstrip().startswith("::")]


class _Resp:
    def __init__(self, status_code: int, text: str):
        self.status_code = status_code
        self.headers = CaseInsensitiveDict({"Content-Type": "application/json"})
        self.text = text


def _serve(monkeypatch, *responses):
    queue = list(responses)
    monkeypatch.setattr(common.requests, "get", lambda *a, **k: queue.pop(0))
    monkeypatch.setattr(common.time, "sleep", lambda *a, **k: None)


def test_the_planted_body_opens_runner_commands_unescaped():
    """The positive control: the check below finds all three commands in the raw body."""
    assert len(_commands(PLANTED)) == 3
    assert _commands(common.escape_controls(PLANTED)) == []
    assert common.escape_controls(PLANTED) == ESCAPED


def test_a_429_dump_prints_the_body_escaped_on_its_own_line(monkeypatch, capsys):
    """The dump, one per 429, and the exhaustion it ends in: no server line opens a command."""
    _serve(monkeypatch, *[_Resp(429, PLANTED) for _ in range(common.MAX_RETRIES)])
    with pytest.raises(common.RetriesExhausted) as ei:
        common._get(URL)
    err = capsys.readouterr().err
    assert err.count(f"    body: {ESCAPED}\n") == common.MAX_RETRIES
    assert _commands(err) == []
    message = "".join(traceback.format_exception(ei.value))
    assert f"(last: HTTP 429: {ESCAPED})" in message and _commands(message) == []
    assert ei.value.body == PLANTED


def test_an_error_status_carries_the_body_escaped_in_its_message(monkeypatch):
    """HttpError's message is one line, the body escaped behind psephos's words; `.body` raw."""
    _serve(monkeypatch, _Resp(403, PLANTED))
    with pytest.raises(common.HttpError) as ei:
        common._get(URL)
    assert str(ei.value) == f"HTTP 403 for {URL}: {ESCAPED}"
    assert _commands("".join(traceback.format_exception(ei.value))) == []
    assert ei.value.body == PLANTED


CURSOR = "https://api.example/v1/thing?cursor=abc\n::error::from the cursor"
CURSOR_ESCAPED = "https://api.example/v1/thing?cursor=abc\\n::error::from the cursor"


def test_a_url_the_server_handed_back_is_escaped_on_every_path(monkeypatch, capsys):
    """A cursor walk fetches the URL the server returned (litigation's `next`, executive's
    `next_page_url`), and the 429 dump and both messages name it; `.url` keeps it raw."""
    _serve(monkeypatch, _Resp(404, "gone"))
    with pytest.raises(common.HttpError) as gone:
        common._get(CURSOR)
    _serve(monkeypatch, *[_Resp(429, "slow down") for _ in range(common.MAX_RETRIES)])
    with pytest.raises(common.RetriesExhausted) as spent:
        common._get(CURSOR)
    err = capsys.readouterr().err
    assert err.count(f"  429 from {CURSOR_ESCAPED}\n") == common.MAX_RETRIES
    assert str(gone.value) == f"HTTP 404 for {CURSOR_ESCAPED}: gone"
    assert str(spent.value).startswith(f"GET failed after {common.MAX_RETRIES} attempts: "
                                       f"{CURSOR_ESCAPED} (last: HTTP 429: slow down)")
    for text in (str(gone.value), str(spent.value), err):
        assert _commands(text) == []
    assert gone.value.url == CURSOR


def test_litigation_names_the_cursor_it_was_handed_escaped(monkeypatch):
    """Empty pages past CourtListener's `next`: the RuntimeError names that URL on one line."""
    from collectors import litigation
    monkeypatch.setattr(litigation.common, "http_get",
                        lambda *a, **k: {"results": [], "next": CURSOR})
    monkeypatch.setattr(litigation.time, "sleep", lambda *a, **k: None)
    with pytest.raises(RuntimeError) as info:
        litigation._fetch_page(CURSOR, None, {})
    assert str(info.value) == f"persistent empty pages from {CURSOR_ESCAPED} (rate-limited?)"
    assert _commands(str(info.value)) == []


def test_a_line_separator_in_a_body_cannot_forge_the_verdicts_last_line():
    """Python's splitlines breaks at U+2028 and U+2029, and the Verdict's last_line reads a
    part's log with it (Corey, 2026-12-21): escaped, the body stays on the exception's line."""
    from tools import collect_verdict
    body = "denied ::error::forged by the server"
    assert len(body.splitlines()) == 3                     # the control: raw, it breaks twice
    exc = common.HttpError(403, URL, body)
    log = ("  litigation: walking dockets\n"
           "Traceback (most recent call last):\n"
           f"common.HttpError: {exc}\n")
    assert collect_verdict.last_line(log) == (f"common.HttpError: HTTP 403 for {URL}: "
                                              "denied\\u2028::error::forged\\u2029by the server")
    assert exc.body == body


def test_an_uncaught_error_prints_a_traceback_that_opens_no_command():
    """The traceback Python prints at exit, read off a real process's stderr."""
    code = ("import common\n"
            f"raise common.HttpError(403, {URL!r}, {PLANTED!r})\n")
    env = dict(os.environ, PYTHONPATH=str(REPO), PYTHONIOENCODING="utf-8")
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env,
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 1
    assert f"common.HttpError: HTTP 403 for {URL}: {ESCAPED}" in done.stderr
    assert _commands(done.stderr) == []


PUT = "INSERT INTO t (k) VALUES (?)"


def _step_refusal(message: str) -> dict:
    """Turso's pipeline reply refusing the one statement of a batch, PRAGMA and BEGIN ok."""
    ok = {"affected_row_count": 0}
    return {"results": [{"type": "ok", "response": {"type": "batch", "result": {
        "step_results": [ok, ok, None, None, ok],
        "step_errors": [None, None, {"message": message, "code": "SQLITE_ERROR"}, None, None]}}}]}


def test_turso_refusals_reach_the_batch_messages_escaped():
    """A refused step and a refused batch: one line each, `.reason` raw."""
    with pytest.raises(db.BatchError) as step:
        db.batch_counts(_step_refusal(PLANTED), [(PUT, ["a"])])
    assert str(step.value).endswith(f": {ESCAPED} (code SQLITE_ERROR)")
    assert step.value.reason == f"{PLANTED} (code SQLITE_ERROR)"
    refused = {"results": [{"type": "error", "error": {"message": PLANTED, "code": "AUTH"}}]}
    with pytest.raises(db.BatchError) as whole:
        db.batch_counts(refused, [(PUT, ["a"])])
    assert str(whole.value) == f"batch: the pipeline refused the batch: {ESCAPED} (code AUTH)"
    for exc in (step.value, whole.value):
        assert _commands("".join(traceback.format_exception(exc))) == []


def test_a_pipeline_error_status_carries_its_body_escaped(tmp_path, monkeypatch):
    server = _Hrana(str(tmp_path / "remote.db"), [(400, PLANTED)])
    monkeypatch.setattr(db.requests, "Session", server.session)
    conn = db._Conn(raw=None, url="libsql://fixture.turso.io", token="fixture-token-0123456789")
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a"])])
    assert str(info.value) == f"batch: the pipeline answered HTTP 400: {ESCAPED}"


@pytest.mark.parametrize("raised", [
    db.BatchError("batch: statement 1 of 1 failed", batch_step=1, reason=PLANTED),
    db.BatchError(f"batch: an error whose message holds the server's text raw: {PLANTED}"),
])
def test_init_dbs_schema_error_carries_turso_s_text_escaped(monkeypatch, raised):
    """init_db's SchemaError goes up uncaught through every collector, so its traceback is the
    one most likely to print: a refused statement and a refused batch both stay on one line."""
    def refuse(*args, **kwargs):
        raise raised
    monkeypatch.setattr(db, "batch", refuse)
    with pytest.raises(db.SchemaError) as info:
        db._apply_schema(object(), "CREATE TABLE t (k TEXT);\n")
    assert ESCAPED in str(info.value)
    assert _commands("".join(traceback.format_exception(info.value))) == []


def test_a_legiscan_alert_reaches_its_message_escaped():
    exc = state.LegiScanError("getMasterList", {"status": "ERROR", "alert": {"message": PLANTED}})
    assert str(exc) == f"LegiScan getMasterList status=ERROR: {ESCAPED}"
    assert exc.alert_message == PLANTED and _commands(str(exc)) == []
