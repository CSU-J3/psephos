"""init_db's Turso branch sends schema.sql to Turso as one db.batch transaction (Corey,
2026-12-20, amending the morning's ruling of one statement at a time).

WHY THIS EXISTS. libsql's executescript drops a failing statement's error and skips every
statement after it (found 2026-12-18, pinned in test_db_batch.py), so a statement Turso
refused left init_db returning and the run green. The branch now splits the file with
sqlite3.complete_statement, commits the migrations, and sends the pieces as one batch, which
reads each step's error: a refused statement rolls the whole file back and raises
db.SchemaError naming it by its place and first line, and a transport error goes up as
itself for the retry ladder, which re-runs the whole bootstrap. Both views are dropped and
made inside the transaction, so neither is ever absent. The run-level half, a planted
statement turning collect.yml's collectors step red, is in test_collect_failed_step.py.

Two routes in. A libsql:// URL takes production's path: the migrations on libsql over a
local file, and the batch posted to `_Hrana`, Turso's pipeline played by SQLite over the same
file (tests/hrana_fake.py). A `file:` URL, which collect.yml's step test and the heartbeat's
use, runs the same batch locally on libsql. No network.

Run:  pytest tests/test_schema_bootstrap.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest
import requests

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import db  # noqa: E402
from hrana_fake import WalFileRefused, _Hrana, rollback_journal  # noqa: E402

libsql = pytest.importorskip("libsql")
_REAL_CONNECT = libsql.connect     # captured before any test patches db.libsql.connect

SCHEMA = REPO / "schema.sql"
PLANTED = "CREATE INDEX IF NOT EXISTS idx_planted ON cases(no_such_column);"
TOKEN = "PLANTED-turso-token-0123456789abcdef"
URL = "libsql://psephos-schema-fixture.turso.io"
HOST = "psephos-schema-fixture.turso.io"
BAD_GATEWAY = "Hrana: api error: status=502 Bad Gateway, upstream forward failed"


def _turso_branch(monkeypatch, path: Path) -> None:
    """Route init_db down its Turso branch onto a local file libsql opens: a `file:` URL."""
    monkeypatch.delenv(db.REQUIRE_REMOTE_ENV, raising=False)
    monkeypatch.setenv("TURSO_DATABASE_URL", f"file:{path.as_posix()}")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", TOKEN)


def _objects(path: Path) -> set[tuple[str, str, str]]:
    with sqlite3.connect(path) as c:
        return {tuple(r) for r in c.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}


def _names(path: Path) -> set[str]:
    return {name for _, name, _ in _objects(path)}


def _pieces() -> list[str]:
    """schema.sql's statements, its two PRAGMAs among them, as the file holds them."""
    return db._schema_statements(SCHEMA.read_text(encoding="utf-8"))


def _sent() -> list[str]:
    """The statements the batch sends: the file's, its PRAGMAs left out."""
    return [p for p in _pieces() if not db._is_pragma(p)]


def _planted_after(tmp_path: Path, marker: str) -> tuple[Path, int, int]:
    """schema.sql with PLANTED after the statement that starts `marker`, mid-file. Returns
    the file, the planted statement's place in it, PRAGMAs counted, and its count."""
    pieces = _pieces()
    at = next(i for i, p in enumerate(pieces) if db._statement_head(p).startswith(marker)) + 1
    assert 0 < at < len(pieces)            # mid-file: statements on both sides
    planted = tmp_path / "planted.sql"
    planted.write_text("\n\n".join(pieces[:at] + [PLANTED] + pieces[at:]) + "\n", encoding="utf-8")
    return planted, at + 1, len(pieces) + 1


def _broken_view(tmp_path: Path) -> tuple[Path, int, int]:
    """schema.sql with record_items' CREATE VIEW a syntax error: SQLite checks a view's
    columns when the view is read, not made, so a missing column would not fail it."""
    pieces = _pieces()
    at = next(i for i, p in enumerate(pieces)
              if db._statement_head(p).startswith("CREATE VIEW record_items "))
    planted = tmp_path / "broken-view.sql"
    planted.write_text("\n\n".join(pieces[:at] + ["CREATE VIEW record_items AS SELECT FROM items;"]
                                   + pieces[at + 1:]) + "\n", encoding="utf-8")
    return planted, at + 1, len(pieces)


def _built(tmp_path: Path, name: str) -> Path:
    """A database the local branch builds, in rollback-journal mode: schema.sql's PRAGMA
    leaves it in WAL, which the pipeline fake refuses (tests/hrana_fake.py)."""
    path = tmp_path / name
    db.init_db(str(path))
    rollback_journal(path)
    return path


class _Raw:
    """A libsql connection to a local file whose `fail_at`-th execute() raises `error`. It
    logs its commits to `events`, beside the pipeline's posts."""

    def __init__(self, path: Path, fail_at: int = 0, error: str = BAD_GATEWAY, events=None):
        self._real = _REAL_CONNECT(str(path))
        self._fail_at, self._error, self.calls, self.closed = fail_at, error, 0, 0
        self._events = events if events is not None else []

    def execute(self, sql, params=None):
        self.calls += 1
        if self.calls == self._fail_at:
            raise ValueError(self._error)
        return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

    def commit(self):
        self._events.append("commit")
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()

    def close(self):
        self.closed += 1
        self._real.close()


def _patched_connect(monkeypatch, factory):
    opened = []

    def fake(database=None, auth_token=None):
        raw = factory(len(opened) + 1)
        opened.append(raw)
        return raw

    monkeypatch.setattr(db.libsql, "connect", fake)
    return opened


class _Pipeline:
    """init_db's Turso branch on production's route: a libsql:// URL, libsql over `path` for
    the migrations, `_Hrana` over the same file for the batch, and the ladder's sleeps kept."""

    def __init__(self, monkeypatch, path: Path, script=()):
        monkeypatch.delenv(db.REQUIRE_REMOTE_ENV, raising=False)
        monkeypatch.setenv("TURSO_DATABASE_URL", URL)
        monkeypatch.setenv("TURSO_AUTH_TOKEN", TOKEN)
        self.events: list[str] = []
        self.slept: list[float] = []
        monkeypatch.setattr(db.time, "sleep", self.slept.append)
        self.opened = _patched_connect(monkeypatch, lambda n: _Raw(path, events=self.events))
        self.server = _Hrana(str(path), script)
        post = self.server.post

        def logged(*args, **kwargs):
            self.events.append("post")
            return post(*args, **kwargs)
        self.server.post = logged
        monkeypatch.setattr(db.requests, "Session", self.server.session)

    def steps(self, n: int = 0) -> list[str]:
        return [s["stmt"]["sql"] for s in self.server.posts[n][1]["requests"][0]["batch"]["steps"]]


# --------------------------------------------------------------------------- #
# The fake's WAL refusal (Corey, 2026-12-22)
# --------------------------------------------------------------------------- #
EMPTY_BATCH = {"requests": [{"type": "batch", "batch": {"steps": []}}, {"type": "close"}]}


def test_the_pipeline_fake_refuses_a_file_in_wal_mode_until_it_is_rollback_journal(tmp_path):
    """The local branch leaves its file in WAL. The fake refuses it on connecting, naming
    howtocorrupt's section 2.3, and takes it once the helper has put it in rollback-journal
    mode: ci 51196490102's disk I/O error on Linux fails on the workstation too."""
    path = tmp_path / "wal.db"
    db.init_db(str(path))
    server = _Hrana(str(path))
    with pytest.raises(WalFileRefused, match=r"WAL mode.*howtocorrupt\.html, section 2\.3.*"
                                             r"rollback_journal"):
        server.post("u", json=EMPTY_BATCH)
    rollback_journal(path)
    assert server.post("u", json=EMPTY_BATCH).status_code == 200
    new = tmp_path / "new.db"                    # a file the pipeline makes from nothing
    assert _Hrana(str(new)).post("u", json=EMPTY_BATCH).status_code == 200 and new.exists()


def test_a_wal_fixture_reaches_pytest_as_the_refusal_through_init_db(tmp_path, monkeypatch):
    """No handler in db.py folds the refusal into a SchemaError a test's pytest.raises could
    match: it reaches pytest as itself, and the batch is never run."""
    path = tmp_path / "wal.db"
    db.init_db(str(path))
    pipe = _Pipeline(monkeypatch, path)
    with pytest.raises(WalFileRefused):
        db.init_db()
    assert len(pipe.server.posts) == 1 and pipe.slept == []
    assert all(raw.closed for raw in pipe.opened)          # the migrations' libsql, closed


# --------------------------------------------------------------------------- #
# The split
# --------------------------------------------------------------------------- #
def test_the_split_keeps_trigger_bodies_quotes_and_comments_whole():
    script = (
        "-- a comment; not a statement\n"
        "CREATE TABLE t (x TEXT, y TEXT);\n"
        "/* a block; comment */\n"
        "CREATE TRIGGER tr AFTER INSERT ON t BEGIN\n"
        "  UPDATE t SET y = 'one;two' WHERE x = NEW.x;\n"
        "  UPDATE t SET y = y || ';' WHERE x = NEW.x;\n"
        "END;\n"
        "INSERT INTO t (x) VALUES ('a;b'); CREATE TABLE \"semi;colon\" (z);\n"
        "-- a trailing comment; after the last statement\n")
    pieces = db._schema_statements(script)
    assert [db._statement_head(p) for p in pieces] == [
        "CREATE TABLE t (x TEXT, y TEXT);",
        "CREATE TRIGGER tr AFTER INSERT ON t BEGIN",
        "INSERT INTO t (x) VALUES ('a;b');",
        'CREATE TABLE "semi;colon" (z);']
    assert pieces[1].endswith("END;") and "'one;two'" in pieces[1]
    # Each piece is one statement: run in order, one execute() each, they build the same
    # database as the whole script in one executescript.
    one, whole = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    for p in pieces:
        one.execute(p)
    whole.executescript(script)
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
    assert one.execute(q).fetchall() == whole.execute(q).fetchall()
    assert one.execute("SELECT x, y FROM t").fetchall() == [("a;b", "one;two;")]


def test_comments_alone_and_stray_semicolons_are_dropped():
    assert db._schema_statements("-- only a comment;\n;\n/* x; */ ;\n\n") == []
    assert db._schema_statements("CREATE TABLE a (x);;\n") == ["CREATE TABLE a (x);"]


def test_text_after_the_last_semicolon_raises_as_a_statement_cut_short():
    with pytest.raises(db.SchemaError, match=r"no semicolon: CREATE TABLE b \(x\)"):
        db._schema_statements("CREATE TABLE a (x);\n-- b follows\nCREATE TABLE b (x)\n")


def test_schema_sql_splits_into_one_statement_a_piece():
    """Its shape, read off the live file: every piece runs alone through the standard
    library's execute(), which refuses a string holding two, and the pieces in order build
    what the whole file builds."""
    pieces = _pieces()
    assert pieces and all(p.endswith(";") for p in pieces)
    assert [db._statement_head(p) for p in pieces if db._is_pragma(p)] == [
        "PRAGMA journal_mode = WAL;", "PRAGMA foreign_keys = ON;"]
    one, whole = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    for p in pieces:
        one.execute(p)
    whole.executescript(SCHEMA.read_text(encoding="utf-8"))
    q = "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
    assert one.execute(q).fetchall() == whole.execute(q).fetchall()


def test_libsql_execute_runs_the_first_of_two_statements_and_drops_the_second(tmp_path):
    """Why each piece must hold one statement on a `file:` URL: libsql's execute() runs the
    first statement of a string holding two and drops the second without an error. This
    pins libsql 0.1.11 on a local file; a libsql that raises here would make a bad split loud
    on its own."""
    path = tmp_path / "two.db"
    raw = _REAL_CONNECT(str(path))
    raw.execute("CREATE TABLE a1 (x); CREATE TABLE a2 (x);")
    raw.commit()
    raw.close()
    assert {"a1"} <= _names(path) and "a2" not in _names(path)


# --------------------------------------------------------------------------- #
# Production's route: the migrations, then one pipeline request
# --------------------------------------------------------------------------- #
def test_the_file_goes_to_turso_as_one_pipeline_request_after_the_migrations_commit(
        tmp_path, monkeypatch):
    """One POST per run carries every piece in the file's order between BEGIN and COMMIT,
    each view's DROP and CREATE among them, and the migrations' commit comes before it. The
    database it builds is the local branch's, and a second run builds it again."""
    local, turso = _built(tmp_path, "local.db"), tmp_path / "turso.db"
    pipe = _Pipeline(monkeypatch, turso)
    db.init_db()
    assert pipe.steps(0) == ["PRAGMA foreign_keys = ON", "BEGIN IMMEDIATE", *_sent(), "COMMIT",
                             "ROLLBACK"]
    assert pipe.events == ["commit", "post"]
    assert pipe.server.posts[0][2]["Authorization"] == f"Bearer {TOKEN}"
    db.init_db()
    assert pipe.events == ["commit", "post"] * 2 and len(pipe.server.posts) == 2
    assert pipe.server.closed == 2 and all(raw.closed == 1 for raw in pipe.opened)
    assert _objects(turso) == _objects(local)
    assert pipe.slept == []


def test_a_planted_statement_rolls_the_file_back_and_raises_naming_it(tmp_path, monkeypatch):
    """A statement Turso refuses, mid-file: nothing of the file lands, the statements before
    it included, and init_db raises naming its place, its text and the server's reason.
    Through executescript the same file returned without an error, the schema cut short."""
    planted, place, count = _planted_after(tmp_path, "CREATE TABLE IF NOT EXISTS cases")
    fresh = tmp_path / "fresh.db"
    pipe = _Pipeline(monkeypatch, fresh)
    with pytest.raises(db.SchemaError) as caught:
        db.init_db(schema=str(planted))
    assert str(caught.value) == (
        f"schema.sql statement {place} of {count} failed ({PLANTED}), and the file rolled "
        "back: SQLite error: no such column: no_such_column (code SQLITE_ERROR)")
    assert _names(fresh) == set()              # cases, before it, rolled back with it
    assert len(pipe.server.posts) == 1 and pipe.slept == []

    built = _built(tmp_path, "built.db")
    before = _objects(built)
    _Pipeline(monkeypatch, built)
    with pytest.raises(db.SchemaError, match=rf"^schema.sql statement {place} of {count} "):
        db.init_db(schema=str(planted))
    assert _objects(built) == before           # both views as they stood, dropped and kept


def test_a_refused_create_view_leaves_both_views_as_they_stood(tmp_path, monkeypatch):
    """record_items' DROP runs inside the batch, its CREATE fails, and the rollback puts the
    view back: a reader never meets it absent, and the next run's file makes it again."""
    built = _built(tmp_path, "built.db")
    before = _objects(built)
    planted, place, count = _broken_view(tmp_path)
    pipe = _Pipeline(monkeypatch, built)
    with pytest.raises(db.SchemaError, match=rf"^schema.sql statement {place} of {count} "
                                             r"failed \(CREATE VIEW record_items AS SELECT"):
        db.init_db(schema=str(planted))
    assert _objects(built) == before
    heads = [db._statement_head(s) for s in pipe.steps(0)]
    assert heads.index("DROP VIEW IF EXISTS record_items;") + 1 == next(
        i for i, h in enumerate(heads) if h.startswith("CREATE VIEW record_items AS SELECT"))
    db.init_db()
    assert _objects(built) == before


def test_undated_twins_held_raise_and_leave_the_schema_as_it_stood(tmp_path, monkeypatch):
    """The undated index's one failure on data, which libsql's executescript dropped: init_db
    raises on it on the pipeline, and the file rolls back, the views' remakes with it."""
    path = _built(tmp_path, "twins.db")
    with sqlite3.connect(path) as c:
        c.execute("DROP INDEX uq_bill_actions_undated")
        c.execute("INSERT INTO bills (bill_id, congress, bill_type, number) "
                  "VALUES ('s1383-119', 119, 's', 1383)")
        c.executemany("INSERT INTO bill_actions (bill_id, action_at, action_text) "
                      "VALUES (?, NULL, ?)", [("s1383-119", "Hearing.")] * 2)
    before = _objects(path)
    _Pipeline(monkeypatch, path)
    n = len(_pieces())
    # Its place is the file's own, PRAGMAs counted: a reader counting schema.sql lands on it.
    with pytest.raises(db.SchemaError, match=rf"^schema.sql statement {n} of {n} failed "
                                             r"\(CREATE UNIQUE INDEX IF NOT EXISTS "
                                             r"uq_bill_actions_undated\).*UNIQUE constraint failed"):
        db.init_db()
    assert _objects(path) == before and "uq_bill_actions_undated" not in _names(path)


def test_the_batch_waits_out_another_connections_write_and_commits(tmp_path, monkeypatch):
    """Another connection holds the write lock as the batch arrives. Its BEGIN IMMEDIATE
    takes the lock before any statement, where the busy wait applies, and the batch commits
    once the writer does. A deferred BEGIN read the first 16 no-ops and met the lock at the
    first DROP VIEW as "database is locked" at once, and the run went red (the review,
    2026-12-20)."""
    built = _built(tmp_path, "built.db")
    before = _objects(built)
    writer = sqlite3.connect(built, check_same_thread=False, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO sources (id, name, channel, kind, url, admiralty_source, "
                   "admiralty_info) VALUES ('held', 'held', 'news', 'rss', 'u', 'C', '3')")
    released = threading.Timer(0.5, lambda: writer.execute("COMMIT"))
    pipe = _Pipeline(monkeypatch, built)
    started = time.monotonic()
    released.start()
    try:
        db.init_db()
    finally:
        released.join()
        writer.close()
    assert time.monotonic() - started >= 0.4      # it waited on the lock
    assert len(pipe.server.posts) == 1 and pipe.slept == []
    assert _objects(built) == before


def test_the_migrations_commit_first_and_stand_when_the_batch_fails(tmp_path, monkeypatch):
    """A table that predates a column gains it from the migrations, committed before the
    batch is sent, so a refused statement in the file leaves the column added."""
    path = _built(tmp_path, "old.db")
    with sqlite3.connect(path) as c:
        c.execute("ALTER TABLE cases DROP COLUMN display_caption")
    planted, place, count = _planted_after(tmp_path, "CREATE TABLE IF NOT EXISTS cases")
    pipe = _Pipeline(monkeypatch, path)
    with pytest.raises(db.SchemaError, match=rf"^schema.sql statement {place} of {count} "):
        db.init_db(schema=str(planted))
    with sqlite3.connect(path) as c:
        assert "display_caption" in [r[1] for r in c.execute("PRAGMA table_info(cases)")]
    assert "idx_planted" not in _names(path) and pipe.events == ["commit", "post"]


def test_a_transport_error_on_the_pipeline_reruns_the_whole_bootstrap(tmp_path, monkeypatch,
                                                                      capsys):
    """A dropped connection goes up as itself, scrubbed of the host urllib3 names, to the
    ladder, which sleeps once and runs the migrations and the batch again on a fresh
    connection. The batch's own retry is not used."""
    local, turso = _built(tmp_path, "local.db"), tmp_path / "turso.db"
    drop = requests.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): "
                                    "Max retries exceeded")
    pipe = _Pipeline(monkeypatch, turso, script=[drop])
    db.init_db()
    assert pipe.slept == [1.5] and len(pipe.opened) == 2 and len(pipe.server.posts) == 2
    assert pipe.events == ["commit", "post", "commit", "post"]
    err = capsys.readouterr().err
    assert "db: schema bootstrap hit a transport error (ConnectionError: " in err
    assert HOST not in err and "retry 1 of 3 in 1.5s" in err
    assert _objects(turso) == _objects(local)


def test_a_pipeline_transport_error_that_outlasts_the_ladder_raises_as_itself(tmp_path,
                                                                             monkeypatch):
    """Four attempts, three sleeps, and then the edge's 502 propagates as the pipeline's
    transport error, never as a SchemaError, and nothing of the file landed."""
    turso = tmp_path / "turso.db"
    pipe = _Pipeline(monkeypatch, turso, script=[502] * 4)
    with pytest.raises(db._PipelineTransport, match="^HTTP 502$") as caught:
        db.init_db()
    assert caught.value.__cause__ is None
    assert pipe.slept == [1.5, 3.0, 6.0] and len(pipe.server.posts) == 4
    assert _names(turso) == set()


def test_any_other_failure_of_the_batch_is_a_schema_error_without_a_retry(tmp_path,
                                                                         monkeypatch):
    """A status the edge doesn't send for a transport failure, here a refused token, is no
    transport error: it raises at once as a SchemaError naming the batch."""
    turso = tmp_path / "turso.db"
    pipe = _Pipeline(monkeypatch, turso, script=[(401, "unauthorized")])
    with pytest.raises(db.SchemaError) as caught:
        db.init_db()
    assert str(caught.value) == (
        f"schema.sql's batch of {len(_sent())} statements failed: BatchError: batch: "
        "the pipeline answered HTTP 401: unauthorized")
    assert pipe.slept == [] and len(pipe.server.posts) == 1


def test_a_refusal_whose_text_reads_like_a_transport_failure_is_not_retried(tmp_path,
                                                                          monkeypatch):
    """A refused statement is a refusal by its type: a server reason that says "timed out"
    raises at once as a SchemaError, with no sleep and no second post, where the ladder's
    match on the text would read it as a transport failure."""
    n = len(_sent())
    results = [{"affected_row_count": 0}] * 2 + [None] * (n + 1) + [{"affected_row_count": 0}]
    errors = [None, None, {"message": "SQLite error: interrupted, the statement timed out",
                           "code": "SQLITE_INTERRUPT"}] + [None] * (n + 1)
    reply = {"results": [{"type": "ok", "response": {"type": "batch", "result": {
        "step_results": results, "step_errors": errors}}}, {"type": "ok"}]}
    pipe = _Pipeline(monkeypatch, tmp_path / "turso.db", script=[(200, json.dumps(reply))])
    with pytest.raises(db.SchemaError, match=r"statement timed out \(code SQLITE_INTERRUPT\)$"):
        db.init_db()
    assert pipe.slept == [] and len(pipe.server.posts) == 1
    assert not db._is_transport_error(db.SchemaError("connection closed"))
    assert not db._is_transport_error(db.BatchError("batch: ... timed out"))


def test_a_schema_error_carries_no_credential_and_no_chain(tmp_path, monkeypatch):
    """The error goes to the run's log and, as its last line, to the Verdict's issue body. A
    step error naming the token and the host reaches it scrubbed, cut to 300 characters, and
    no chained exception carries either past it."""
    n = len(_sent())
    results = [{"affected_row_count": 0}] * 2 + [None] * (n + 1) + [{"affected_row_count": 0}]
    errors = [None, None, {"message": f"SQLite error: near {HOST}: syntax error {TOKEN} "
                                      + "x" * 400, "code": "SQLITE_ERROR"}] + [None] * (n + 1)
    reply = {"results": [{"type": "ok", "response": {"type": "batch", "result": {
        "step_results": results, "step_errors": errors}}}, {"type": "ok"}]}
    turso = tmp_path / "turso.db"
    _Pipeline(monkeypatch, turso, script=[(200, json.dumps(reply))])
    with pytest.raises(db.SchemaError) as caught:
        db.init_db()
    msg = str(caught.value)
    place = _pieces().index(_sent()[0]) + 1     # the batch's first, the file's third
    head = db._statement_head(_sent()[0])
    assert place == 3
    assert msg.startswith(f"schema.sql statement {place} of {len(_pieces())} failed ({head}), "
                          "and the file rolled back: SQLite error: near ")
    assert TOKEN not in msg and HOST not in msg and len(msg.split("back: ", 1)[1]) == 300
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


# --------------------------------------------------------------------------- #
# The `file:` route: the same batch, run locally on libsql
# --------------------------------------------------------------------------- #
def test_a_file_url_builds_what_the_local_branch_builds_and_runs_again(tmp_path, monkeypatch):
    local, turso = _built(tmp_path, "local.db"), tmp_path / "turso.db"
    _turso_branch(monkeypatch, turso)
    db.init_db()
    db.init_db()                       # idempotent: every statement a no-op or a remake
    assert _objects(turso) == _objects(local)
    assert {"record_items", "record_entries", "uq_bill_actions_undated"} <= _names(turso)


def test_a_file_url_rolls_a_planted_statement_back_and_raises_naming_it(tmp_path, monkeypatch):
    """The batch runs as one local transaction, BEGIN to COMMIT, so a refused statement takes
    the whole file back here too, and the error names it as the pipeline's does."""
    planted, place, count = _planted_after(tmp_path, "CREATE TABLE IF NOT EXISTS cases")
    turso = tmp_path / "turso.db"
    _turso_branch(monkeypatch, turso)
    with pytest.raises(db.SchemaError) as caught:
        db.init_db(schema=str(planted))
    assert str(caught.value) == (
        f"schema.sql statement {place} of {count} failed ({PLANTED}), and the file rolled "
        "back: ValueError: no such column: no_such_column")
    assert _names(turso) == set()


def test_a_file_url_keeps_both_views_when_a_create_view_fails(tmp_path, monkeypatch):
    built = _built(tmp_path, "built.db")
    before = _objects(built)
    planted, place, count = _broken_view(tmp_path)
    _turso_branch(monkeypatch, built)
    with pytest.raises(db.SchemaError, match=rf"^schema.sql statement {place} of {count} "
                                             r"failed \(CREATE VIEW record_items AS SELECT"):
        db.init_db(schema=str(planted))
    assert _objects(built) == before


def test_a_file_url_raises_on_undated_twins_and_leaves_the_schema_as_it_stood(tmp_path,
                                                                             monkeypatch):
    path = _built(tmp_path, "twins.db")
    with sqlite3.connect(path) as c:
        c.execute("DROP INDEX uq_bill_actions_undated")
        c.execute("INSERT INTO bills (bill_id, congress, bill_type, number) "
                  "VALUES ('s1383-119', 119, 's', 1383)")
        c.executemany("INSERT INTO bill_actions (bill_id, action_at, action_text) "
                      "VALUES (?, NULL, ?)", [("s1383-119", "Hearing.")] * 2)
    before = _objects(path)
    _turso_branch(monkeypatch, path)
    with pytest.raises(db.SchemaError, match=r"\(CREATE UNIQUE INDEX IF NOT EXISTS "
                                             r"uq_bill_actions_undated\).*UNIQUE constraint failed"):
        db.init_db()
    assert _objects(path) == before


def test_a_transport_error_mid_batch_on_a_file_url_retries_the_whole_bootstrap(tmp_path,
                                                                              monkeypatch):
    """A 502 on a statement deep in the file goes up as itself, the retry ladder reads it,
    and the second connection runs the migrations and the batch from their start."""
    local, turso = _built(tmp_path, "local.db"), tmp_path / "turso.db"
    _turso_branch(monkeypatch, turso)
    slept = []
    monkeypatch.setattr(db.time, "sleep", slept.append)
    deep = len(db._MIGRATIONS) + 20    # past the migrations' probes and the BEGIN
    opened = _patched_connect(monkeypatch, lambda n: _Raw(turso, fail_at=deep if n == 1 else 0))
    db.init_db()
    assert len(opened) == 2 and slept == [1.5] and opened[0].closed == 1
    assert opened[0].calls == deep
    assert _objects(turso) == _objects(local)


def test_a_transport_error_on_a_file_url_that_outlasts_the_ladder_raises_as_itself(
        tmp_path, monkeypatch):
    """Four attempts, three sleeps, and then the 502 propagates as itself, never wrapped as
    a SchemaError: the ladder's contract on every remote path (tests/test_db.py)."""
    turso = tmp_path / "turso.db"
    _turso_branch(monkeypatch, turso)
    slept = []
    monkeypatch.setattr(db.time, "sleep", slept.append)
    deep = len(db._MIGRATIONS) + 20
    opened = _patched_connect(monkeypatch, lambda n: _Raw(turso, fail_at=deep))
    with pytest.raises(ValueError, match="status=502") as caught:
        db.init_db()
    assert type(caught.value) is ValueError
    assert len(opened) == 4 and slept == [1.5, 3.0, 6.0]
    assert _names(turso) == set()


def test_a_file_url_schema_error_is_scrubbed_and_drops_the_chain(tmp_path, monkeypatch):
    turso = tmp_path / "turso.db"
    _turso_branch(monkeypatch, turso)
    first = len(db._MIGRATIONS) + 2    # a fresh file: the probes, the BEGIN, then statement 1
    _patched_connect(monkeypatch, lambda n: _Raw(turso, fail_at=first,
                                                  error=f'near "x": syntax error {TOKEN}'))
    with pytest.raises(db.SchemaError) as caught:
        db.init_db()
    msg = str(caught.value)
    assert msg.startswith(f"schema.sql statement 3 of {len(_pieces())} failed (")
    assert 'ValueError: near "x": syntax error' in msg and TOKEN not in msg
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
