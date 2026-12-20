"""db.batch: many statements, one transaction, one round trip on Turso (Corey, 2026-12-13).

WHY THIS EXISTS. libsql sends each statement as its own Hrana request, so a write's length is
its statement count times the runner's round trip to Turso. S. 1383's write was 438 statements:
1.70s from a us-west-2 runner and 68.62s from eastus2 (run 48987971127). `batch` posts them as
one pipeline request that commits whole or not at all, and retries it once on a transport
error. These tests drive the remote path against `_Hrana`, Turso's /v2/pipeline played by an
in-memory SQLite database, and the local path against a SQLite file; the last ones drive
legislation's write_bill through both and compare what each wrote. No network.

Run:  pytest tests/test_db_batch.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import traceback
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)

import db  # noqa: E402
from collectors import legislation as leg  # noqa: E402

URL = "libsql://psephos-fixture-host.turso.io"
HOST = "psephos-fixture-host.turso.io"
TOKEN = "fixture-token-0123456789-abcdef"


# --------------------------------------------------------------------------- #
# Turso's pipeline, played by SQLite
# --------------------------------------------------------------------------- #
class _Reply:
    def __init__(self, status: int, body):
        self.status_code = status
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        return json.loads(self.text)


def _decode(arg: dict):
    kind = arg["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(arg["value"])
    if kind == "float":
        return float(arg["value"])
    if kind == "text":
        return arg["value"]
    raise AssertionError(f"unexpected Hrana value {arg}")


class _Hrana:
    """One /v2/pipeline endpoint over a SQLite file: each POST runs its batch's steps in
    order, each on its condition, and answers in Hrana's shape. `script` lists what the
    next POSTs meet before any reaches the database: an exception raised, an HTTP status
    answered, or a (status, text) reply."""

    def __init__(self, path, script=()):
        self.path = path
        self.script = list(script)
        self.posts: list[tuple[str, dict, dict]] = []
        self.timeouts: list = []
        self.sessions = 0
        self.closed = 0

    def session(self):
        self.sessions += 1
        return self

    def close(self):
        self.closed += 1

    def post(self, url, json=None, timeout=None, headers=None):
        self.posts.append((url, json, headers))
        self.timeouts.append(timeout)
        if self.script:
            nxt = self.script.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            if isinstance(nxt, tuple):
                return _Reply(*nxt)
            return _Reply(nxt, {"error": "scripted"})
        return _Reply(200, self._run(json))

    def _run(self, body: dict) -> dict:
        assert [r["type"] for r in body["requests"]] == ["batch", "close"]
        conn = sqlite3.connect(self.path, isolation_level=None)
        results, errors = [], []

        def holds(cond) -> bool:
            kind = cond["type"]
            if kind == "ok":
                return results[cond["step"]] is not None
            if kind == "error":
                return errors[cond["step"]] is not None
            if kind == "not":
                return not holds(cond["cond"])
            if kind == "and":
                return all(holds(c) for c in cond["conds"])
            if kind == "or":
                return any(holds(c) for c in cond["conds"])
            raise AssertionError(cond)

        try:
            for step in body["requests"][0]["batch"]["steps"]:
                cond = step.get("condition")
                if cond is not None and not holds(cond):
                    results.append(None)
                    errors.append(None)
                    continue
                stmt = step["stmt"]
                try:
                    cur = conn.execute(stmt["sql"], [_decode(a) for a in stmt.get("args", [])])
                except sqlite3.Error as exc:
                    results.append(None)
                    errors.append({"message": f"SQLite error: {exc}", "code": "SQLITE_ERROR"})
                    continue
                results.append({"cols": [], "rows": [], "last_insert_rowid": None,
                                "affected_row_count": max(cur.rowcount, 0)})
                errors.append(None)
        finally:
            conn.close()  # the stream closes with the request; an open transaction rolls back
        return {"baton": None, "base_url": None, "results": [
            {"type": "ok", "response": {"type": "batch", "result": {
                "step_results": results, "step_errors": errors}}},
            {"type": "ok", "response": {"type": "close"}}]}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A remote _Conn whose pipeline is `_Hrana` over a fresh SQLite file holding `t`."""
    path = str(tmp_path / "remote.db")
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    sleeps: list[float] = []
    monkeypatch.setattr(db.time, "sleep", sleeps.append)
    monkeypatch.setenv("TURSO_DATABASE_URL", URL)

    def make(script=()):
        server = _Hrana(path, script)
        monkeypatch.setattr(db.requests, "Session", server.session)
        conn = db._Conn(raw=None, url=URL, token=TOKEN)
        return conn, server, sleeps
    return make


def _rows(path, sql="SELECT k, v FROM t ORDER BY k"):
    with sqlite3.connect(path) as c:
        return c.execute(sql).fetchall()


PUT = "INSERT OR IGNORE INTO t (k, v) VALUES (?, ?)"


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #
def test_one_batch_is_one_post_to_the_pipeline_with_the_token(remote):
    conn, server, _ = remote()
    assert db.batch(conn, [(PUT, ["a", "1"]), (PUT, ["b", None]), (PUT, ["a", "2"])]) == [1, 1, 0]
    assert len(server.posts) == 1
    url, body, headers = server.posts[0]
    assert url == f"https://{HOST}/v2/pipeline"
    assert headers == {"Authorization": f"Bearer {TOKEN}"}
    # A stalled socket raises a timeout the retry can catch; without one it waits forever.
    assert server.timeouts == [db.PIPELINE_TIMEOUT_S]
    steps = body["requests"][0]["batch"]["steps"]
    assert [s["stmt"]["sql"] for s in steps] == [
        "PRAGMA foreign_keys = ON", "BEGIN", PUT, PUT, PUT, "COMMIT", "ROLLBACK"]
    # Each step after the PRAGMA runs on the one before it succeeding; the ROLLBACK on the
    # COMMIT not having run.
    assert [s.get("condition") for s in steps[1:6]] == [
        {"type": "ok", "step": i} for i in range(5)]
    assert steps[6]["condition"] == {"type": "not", "cond": {"type": "ok", "step": 5}}
    assert steps[3]["stmt"]["args"] == [{"type": "text", "value": "b"}, {"type": "null"}]
    assert _rows(server.path) == [("a", "1"), ("b", None)]


def test_a_second_batch_reuses_the_connections_http_session(remote):
    conn, server, _ = remote()
    db.batch(conn, [(PUT, ["a", "1"])])
    db.batch(conn, [(PUT, ["b", "1"])])
    assert server.sessions == 1 and len(server.posts) == 2


@pytest.mark.parametrize("url", ["libsql://h.example.io", "https://h.example.io/",
                                 "wss://h.example.io", "libsql://h.example.io?tls=1"])
def test_the_pipeline_url_is_https_on_the_databases_host(url):
    assert db._pipeline_url(url) == "https://h.example.io/v2/pipeline"


def test_each_parameter_type_has_its_hrana_value():
    assert [db._hrana_value(v) for v in (None, True, 7, 1.5, "x")] == [
        {"type": "null"}, {"type": "integer", "value": "1"}, {"type": "integer", "value": "7"},
        {"type": "float", "value": 1.5}, {"type": "text", "value": "x"}]
    with pytest.raises(TypeError):
        db._hrana_value(b"bytes")


# --------------------------------------------------------------------------- #
# Whole or nothing
# --------------------------------------------------------------------------- #
def test_a_refused_statement_writes_nothing_and_is_named(remote):
    conn, server, sleeps = remote()
    bad = "INSERT INTO t (k, v) VALUES (?, ?)"
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"]), (bad, ["a", "2"]), (PUT, ["z", "1"])])
    assert str(info.value).startswith(
        "batch: statement 2 of 3 (INSERT INTO t) failed, nothing written: SQLite error: "
        "UNIQUE constraint failed: t.k")
    assert _rows(server.path) == []
    assert len(server.posts) == 1 and sleeps == []   # refused, not retried


def test_the_gate_inserts_only_after_a_change(remote):
    conn, server, _ = remote()
    gated = db.insert_ignore_sql("t", {"k": "gated-1", "v": "x"}, after_change=True)
    gated2 = db.insert_ignore_sql("t", {"k": "gated-2", "v": "x"}, after_change=True)
    counts = db.batch(conn, [(PUT, ["a", "1"]), gated, (PUT, ["a", "2"]), gated2])
    assert counts == [1, 1, 0, 0]
    assert [k for k, _ in _rows(server.path)] == ["a", "gated-1"]


# --------------------------------------------------------------------------- #
# The one retry
# --------------------------------------------------------------------------- #
def test_a_transport_error_retries_the_batch_once_on_a_fresh_session_and_says_so(remote, capsys):
    drop = requests.ConnectionError(
        f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: "
        "/v2/pipeline (Caused by connection reset by peer)")
    conn, server, sleeps = remote([drop])
    assert db.batch(conn, [(PUT, ["a", "1"]), (PUT, ["b", "1"])]) == [1, 1]
    assert len(server.posts) == 2 and server.sessions == 2 and server.closed == 1
    assert sleeps == [db._CONNECT_BACKOFF[0]]
    err = capsys.readouterr().err
    assert err.startswith("db: a batch of 2 statements hit a transport error (ConnectionError: ")
    assert err.rstrip().endswith("retrying it once on a fresh connection")
    assert HOST not in err and "[redacted]" in err
    assert _rows(server.path) == [("a", "1"), ("b", "1")]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_an_edge_status_is_a_transport_error_too(remote, status):
    conn, server, _ = remote([status])
    assert db.batch(conn, [(PUT, ["a", "1"])]) == [1]
    assert len(server.posts) == 2


@pytest.mark.parametrize("exc", [requests.ReadTimeout("read timed out"),
                                 requests.ConnectTimeout("connect timed out"),
                                 requests.exceptions.ChunkedEncodingError("reply cut short")])
def test_a_timeout_or_a_reply_cut_short_is_retried(remote, exc):
    conn, server, _ = remote([exc])
    assert db.batch(conn, [(PUT, ["a", "1"])]) == [1]
    assert len(server.posts) == 2 and server.timeouts == [db.PIPELINE_TIMEOUT_S] * 2


def test_a_retry_after_a_commit_whose_reply_was_lost_changes_nothing(remote):
    """A dropped reply can follow a COMMIT the server ran. The statements are idempotent,
    so the retry writes nothing more and counts zero."""
    conn, server, _ = remote()
    db.batch(conn, [(PUT, ["a", "1"])])            # committed; its reply "lost"
    server.script = [requests.ConnectionError("connection reset")]
    assert db.batch(conn, [(PUT, ["a", "1"])]) == [0]
    assert _rows(server.path) == [("a", "1")]


def test_a_second_transport_error_raises_naming_both_tries(remote, capsys):
    conn, server, _ = remote([requests.ConnectionError(f"reset by {HOST}"),
                              requests.ConnectionError(f"reset again by {HOST}")])
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    assert str(info.value) == ("batch: the retry hit a transport error too: ConnectionError: "
                               "reset again by [redacted]")
    assert len(server.posts) == 2 and _rows(server.path) == []


def _host_named(cause_text: str) -> requests.ConnectionError:
    """What requests raises on a refused connection: its text, and urllib3's on its chain,
    name the host."""
    exc = requests.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): Max "
                                   "retries exceeded with url: /v2/pipeline")
    exc.__cause__ = OSError(f"{cause_text} {HOST}")
    return exc


def _printed(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


def test_no_exception_chain_carries_the_host(remote, capsys):
    """The review of this unit (2026-12-13): with both POSTs refused, the raised error's
    traceback printed urllib3's and requests' own exceptions, the bare host in each."""
    conn, server, _ = remote([_host_named("refused by"), _host_named("refused again by")])
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    printed = _printed(info.value)
    assert HOST not in printed and "[redacted]" in printed
    assert HOST not in capsys.readouterr().err


def test_a_cancellation_in_the_retry_sleep_carries_no_host(remote, monkeypatch):
    conn, server, _ = remote([_host_named("refused by")])

    def cancel(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(db.time, "sleep", cancel)
    with pytest.raises(KeyboardInterrupt) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    assert HOST not in _printed(info.value)


def test_another_request_error_raises_scrubbed_without_a_retry(remote):
    conn, server, sleeps = remote([requests.TooManyRedirects(f"Exceeded redirects at {HOST}")])
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    assert str(info.value) == ("batch: the pipeline request failed: TooManyRedirects: "
                               "Exceeded redirects at [redacted]")
    assert HOST not in _printed(info.value)
    assert len(server.posts) == 1 and sleeps == []


def test_a_long_error_body_is_scrubbed_before_it_is_cut(remote):
    conn, server, _ = remote([(500, "x" * 280 + f" upstream {HOST} unavailable")])
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    body = str(info.value).split("HTTP 500: ", 1)[1]
    assert len(body) == 300 and "psephos" not in body


def test_a_200_reply_that_is_not_json_raises(remote):
    conn, server, _ = remote([(200, "<html>edge page</html>")])
    with pytest.raises(db.BatchError, match="reply is not JSON"):
        db.batch(conn, [(PUT, ["a", "1"])])


def _reply(step_results, step_errors):
    return {"results": [{"type": "ok", "response": {"type": "batch", "result": {
        "step_results": step_results, "step_errors": step_errors}}}]}


OK = {"affected_row_count": 1}
ONE = [(PUT, ["a", "1"])]


def test_a_commit_the_server_refused_is_named_and_counts_nothing():
    reply = _reply([OK, OK, OK, None, OK],
                   [None, None, None, {"message": "database is locked", "code": "SQLITE_BUSY"},
                    None])
    with pytest.raises(db.BatchError) as info:
        db.batch_counts(reply, ONE)
    assert str(info.value) == ("batch: COMMIT failed, nothing written: database is locked "
                               "(code SQLITE_BUSY)")


def test_a_commit_that_did_not_run_raises_with_no_step_error():
    with pytest.raises(db.BatchError, match="the COMMIT did not run"):
        db.batch_counts(_reply([OK, OK, OK, None, OK], [None] * 5), ONE)


def test_a_pipeline_level_refusal_carries_its_message_and_code():
    reply = {"results": [{"type": "error", "error": {"message": "Authentication failed",
                                                     "code": "AUTH_FAILED"}}]}
    with pytest.raises(db.BatchError) as info:
        db.batch_counts(reply, ONE)
    assert str(info.value) == ("batch: the pipeline refused the batch: Authentication failed "
                               "(code AUTH_FAILED)")


@pytest.mark.parametrize("status", [400, 401, 500])
def test_any_other_status_raises_without_a_retry(remote, status):
    conn, server, sleeps = remote([status])
    with pytest.raises(db.BatchError) as info:
        db.batch(conn, [(PUT, ["a", "1"])])
    assert str(info.value).startswith(f"batch: the pipeline answered HTTP {status}: ")
    assert len(server.posts) == 1 and sleeps == []


# --------------------------------------------------------------------------- #
# Refusals before any request
# --------------------------------------------------------------------------- #
def test_a_connection_holding_uncommitted_statements_is_refused(remote, tmp_path):
    conn, server, _ = remote()
    conn._pending = True
    with pytest.raises(db.BatchError, match="holds uncommitted statements"):
        db.batch(conn, [(PUT, ["a", "1"])])
    assert server.posts == []
    local = sqlite3.connect(str(tmp_path / "l.db"))
    local.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    local.execute(PUT, ["x", "1"])
    with pytest.raises(db.BatchError, match="holds uncommitted statements"):
        db.batch(local, [(PUT, ["a", "1"])])


def test_a_file_url_takes_the_local_path(tmp_path, remote):
    """libsql opens a `file:` URL locally, and a local file has no pipeline to post to."""
    _, server, _ = remote()
    path = str(tmp_path / "f.db")
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    raw.commit()
    conn = db._Conn(raw, url=f"file:{path}", token=TOKEN)
    assert db.batch(conn, [(PUT, ["a", "1"])]) == [1]
    assert server.posts == [] and _rows(path) == [("a", "1")]


def test_a_read_only_connection_is_refused(remote):
    conn, server, _ = remote()
    conn.fk_enforced = False
    with pytest.raises(RuntimeError, match="READ-ONLY"):
        db.batch(conn, [(PUT, ["a", "1"])])
    assert server.posts == []


# --------------------------------------------------------------------------- #
# The local path
# --------------------------------------------------------------------------- #
def test_the_local_path_commits_whole_or_rolls_back_whole(tmp_path):
    path = str(tmp_path / "l.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    conn.commit()
    gated = db.insert_ignore_sql("t", {"k": "g", "v": "x"}, after_change=True)
    assert db.batch(conn, [(PUT, ["a", "1"]), gated, (PUT, ["a", "2"])]) == [1, 1, 0]
    assert not conn.in_transaction
    with pytest.raises(sqlite3.IntegrityError):
        db.batch(conn, [(PUT, ["b", "1"]), ("INSERT INTO t (k, v) VALUES (?, ?)", ["a", "3"])])
    assert not conn.in_transaction
    assert _rows(path) == [("a", "1"), ("g", "x")]


# --------------------------------------------------------------------------- #
# write_bill through both paths
# --------------------------------------------------------------------------- #
ENTRY = {"bill_id": "s1383-119", "congress": 119, "type": "s", "number": 1383,
         "is_vehicle": True}
WATCH = {"s1383-119", "hr22-119"}
VEHICLES = {"s1383-119"}
A1 = {"actionDate": "2026-02-11", "text": "Passed the House with an amendment.",
      "actionCode": "H38800"}
A2 = {"actionDate": "2026-02-12", "text": "Message on House action received in Senate."}
FETCHED = {
    "detail": {"title": "Fixture vehicle", "sponsors": [{"fullName": "Sen. Fixture"}],
               "introducedDate": "2025-04-10",
               "latestAction": {"text": A2["text"], "actionDate": A2["actionDate"]},
               "cosponsors": {"count": 0}},
    # A1 twice: a fetch can list one action twice, and its second copy adds no item.
    "actions": [A1, A2, dict(A1), {"actionDate": "2026-02-13", "text": ""}],
    "amendments": [{"congress": 119, "type": "SAMDT", "number": 4}],
    "related": [{"congress": 119, "type": "HR", "number": 22,
                 "relationshipDetails": [{"type": "Related bill"}]}],
}
TABLES = {
    "bills": "SELECT bill_id, title, sponsor, latest_action, is_vehicle, cosponsor_count "
             "FROM bills ORDER BY bill_id",
    "bill_actions": "SELECT bill_id, action_at, action_text, action_code FROM bill_actions "
                    "ORDER BY action_at, action_text",
    "items": "SELECT channel, source_id, bill_id, title, occurred_at, content_hash, raw_json "
             "FROM items ORDER BY content_hash",
    "bill_relations": "SELECT bill_id, related_bill_id, relation_type FROM bill_relations "
                      "ORDER BY related_bill_id",
}


def _fresh(path) -> None:
    db.init_db(str(path))
    conn = db.connect(str(path))
    leg.register_source(conn, "https://api.congress.gov/v3", "A", "1")
    conn.commit()
    conn.close()


def _write(conn, fetched=FETCHED):
    counts = leg.write_bill(conn, ENTRY, fetched, "A", "1", VEHICLES, WATCH)
    return {k: counts[k] for k in ("new_actions", "new_items", "new_relations")}


def test_the_pipeline_enforces_foreign_keys_as_a_connection_does(tmp_path, remote):
    """The batch's stream is not the libsql connection, which turns foreign keys on at
    connect: its own first step must, or an action for a bill never written would land."""
    path = tmp_path / "fk.db"
    _fresh(path)
    rconn, server, _ = remote()
    server.path = str(path)
    orphan = db.insert_ignore_sql("bill_actions", {"bill_id": "hr0-119", "action_at": "x",
                                                   "action_text": "y", "action_code": None})
    with pytest.raises(db.BatchError, match="FOREIGN KEY constraint failed"):
        db.batch(rconn, [orphan])
    assert _rows(path, TABLES["bill_actions"]) == []


def test_write_bill_counts_and_gates_each_item_on_its_action(tmp_path):
    path = tmp_path / "local.db"
    _fresh(path)
    conn = db.connect(str(path))
    assert _write(conn) == {"new_actions": 2, "new_items": 2, "new_relations": 2}
    assert len(_rows(path, TABLES["items"])) == 2
    # An action already held whose item is gone gets no item back, as before the batch: the
    # item follows only an action this write added.
    conn.execute("DELETE FROM items WHERE summary = ?", (A2["text"],))
    conn.commit()
    assert _write(conn) == {"new_actions": 0, "new_items": 0, "new_relations": 0}
    assert len(_rows(path, TABLES["items"])) == 1
    conn.close()


def test_every_statement_write_bill_batches_is_idempotent(monkeypatch):
    """The batch's one retry is safe only on statements that can run twice."""
    sent = []

    def record(_conn, statements):
        sent.extend(sql for sql, _ in statements)
        return [0] * len(statements)

    monkeypatch.setattr(db, "batch", record)
    _write(object())
    assert sent and all(s.startswith("INSERT OR IGNORE ") or " ON CONFLICT(" in s for s in sent)


UNDATED = {**FETCHED, "actions": [{"text": "Hearing."}, {"text": "Hearing."}]}
UNDATED_INDEX = "uq_bill_actions_undated"


def test_undated_twins_write_one_action_and_one_item_through_both_paths(tmp_path, remote):
    """The key reads a NULL action_at as one value (Corey, 2026-12-14): the second undated
    copy conflicts on the undated index, its INSERT OR IGNORE drops it, and the gate keeps
    its item out. A second run writes nothing on either path. Before the index each copy
    was a new action, and every run wrote another."""
    local_path, remote_path = tmp_path / "local.db", tmp_path / "remote-undated.db"
    _fresh(local_path)
    _fresh(remote_path)
    conn = db.connect(str(local_path))
    want = {"new_actions": 1, "new_items": 1, "new_relations": 2}
    again = {"new_actions": 0, "new_items": 0, "new_relations": 0}
    assert _write(conn, UNDATED) == want
    assert _write(conn, UNDATED) == again
    conn.close()
    rconn, server, _ = remote()
    server.path = str(remote_path)
    assert _write(rconn, UNDATED) == want
    assert _write(rconn, UNDATED) == again
    for table, sql in TABLES.items():
        assert _rows(remote_path, sql) == _rows(local_path, sql), table
    assert _rows(local_path, "SELECT COUNT(*) FROM bill_actions WHERE action_at IS NULL") \
        == [(1,)]


def test_the_undated_index_leaves_dated_actions_and_other_texts_alone(tmp_path):
    """Only an undated copy of the same text on the same bill conflicts: a dated action
    with that text, and an undated action with another text, are each their own action."""
    path = tmp_path / "local.db"
    _fresh(path)
    conn = db.connect(str(path))
    fetched = {**FETCHED, "actions": [
        {"text": "Hearing."},
        {"text": "Hearing.", "actionDate": "2026-01-05"},
        {"text": "Hearing.", "actionDate": "2026-01-06"},
        {"text": "Markup."},
    ]}
    assert _write(conn, fetched) == {"new_actions": 4, "new_items": 4, "new_relations": 2}
    assert _write(conn, fetched) == {"new_actions": 0, "new_items": 0, "new_relations": 0}
    conn.close()


def test_the_same_undated_text_on_two_bills_is_two_actions(tmp_path):
    """The undated key carries bill_id: H.R. 22's undated "Hearing." is its own action
    beside S. 1383's."""
    path = tmp_path / "local.db"
    _fresh(path)
    conn = db.connect(str(path))
    other = {"bill_id": "hr22-119", "congress": 119, "type": "hr", "number": 22}
    for entry in (ENTRY, other):
        counts = leg.write_bill(conn, entry, UNDATED, "A", "1", VEHICLES, WATCH)
        assert (counts["new_actions"], counts["new_items"]) == (1, 1), entry["bill_id"]
    conn.close()
    assert _rows(path, "SELECT bill_id FROM bill_actions WHERE action_at IS NULL "
                       "ORDER BY bill_id") == [("hr22-119",), ("s1383-119",)]


def _drop_undated_index(path) -> None:
    """The database as it stood before the index: schema.sql's tables, no undated index."""
    with sqlite3.connect(path) as c:
        c.execute(f"DROP INDEX {UNDATED_INDEX}")


def _has_undated_index(path) -> bool:
    with sqlite3.connect(path) as c:
        return c.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                         (UNDATED_INDEX,)).fetchone() is not None


def test_init_db_adds_the_undated_index_to_a_database_that_predates_it(tmp_path):
    """Every collector runs init_db first, so the scheduled run after the push creates the
    index on Turso's existing table, and from then on an undated twin is dropped."""
    path = tmp_path / "old.db"
    _fresh(path)
    _drop_undated_index(path)
    assert not _has_undated_index(path)
    db.init_db(str(path))
    assert _has_undated_index(path)
    conn = db.connect(str(path))
    assert _write(conn, UNDATED)["new_actions"] == 1
    conn.close()


def test_init_db_refuses_a_database_already_holding_undated_twins(tmp_path):
    """Locally the CREATE fails on undated twins already held, and init_db with it. On Turso
    the same failure is silent (the libsql test below), so the push reads Turso's NULL
    action_at count first, 0 of 85 on 2026-12-18, and the run after reads sqlite_master."""
    path = tmp_path / "old-twins.db"
    _fresh(path)
    _drop_undated_index(path)
    conn = db.connect(str(path))
    assert _write(conn, UNDATED)["new_actions"] == 2
    conn.close()
    with pytest.raises(sqlite3.IntegrityError):
        db.init_db(str(path))
    assert not _has_undated_index(path)


def test_libsql_executescript_drops_a_failing_statement_and_skips_the_rest(tmp_path):
    """Why the undated index sits last in schema.sql: init_db's Turso branch runs the schema
    through libsql's executescript, which returns without raising when a statement fails
    and runs none of the statements after it. A statement placed after the index would go
    unapplied, silently, on a database holding undated twins. This pins libsql's behaviour
    on a local file; a libsql that raises here changes the placement's reason."""
    libsql = pytest.importorskip("libsql")
    path = str(tmp_path / "twins.db")
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE bill_actions (bill_id TEXT, action_at TEXT, action_text TEXT, "
                  "UNIQUE(bill_id, action_at, action_text))")
        c.executemany("INSERT INTO bill_actions VALUES (?, NULL, ?)",
                      [("s1383-119", "Hearing.")] * 2)
    raw = libsql.connect(path)
    raw.executescript("CREATE TABLE before_t (x);\n"
                      f"CREATE UNIQUE INDEX {UNDATED_INDEX} ON bill_actions(bill_id, action_text)"
                      " WHERE action_at IS NULL;\n"
                      "CREATE TABLE after_t (x);\n")
    raw.commit()
    raw.close()
    with sqlite3.connect(path) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    assert "before_t" in names
    assert UNDATED_INDEX not in names and "after_t" not in names


def test_the_undated_index_is_schema_sqls_last_statement():
    """Its shape, read off the live file: nothing follows the undated index, so its one
    failure mode on Turso skips nothing else (the test above)."""
    text = (REPO / "schema.sql").read_text(encoding="utf-8")
    body = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("--"))
    statements = [s.strip() for s in body.split(";") if s.strip()]
    assert statements[-1].startswith(f"CREATE UNIQUE INDEX IF NOT EXISTS {UNDATED_INDEX}")


def test_write_bill_writes_the_same_rows_through_the_pipeline_as_locally(tmp_path, remote,
                                                                          monkeypatch):
    local_path, remote_path = tmp_path / "local.db", tmp_path / "remote-bill.db"
    _fresh(local_path)
    _fresh(remote_path)
    conn = db.connect(str(local_path))
    local_counts = _write(conn)
    conn.close()
    rconn, server, _ = remote()
    server.path = str(remote_path)
    assert _write(rconn) == local_counts
    assert len(server.posts) == 1                      # one bill, one round trip
    for table, sql in TABLES.items():
        assert _rows(remote_path, sql) == _rows(local_path, sql), table
    # The second write, the steady state a scheduled run meets: still one request, nothing new.
    assert _write(rconn) == {"new_actions": 0, "new_items": 0, "new_relations": 0}
    assert len(server.posts) == 2
