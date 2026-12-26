"""Wrapper suite for db._Conn / _Cur / _Row (the remote/libSQL adapters).

CI's pytest runs on local SQLite (no Turso creds), so the remote wrapper would
otherwise go untested. These tests exercise db._Cur directly over a fake cursor
that mimics libsql 0.1.x exactly: it supports fetchone/fetchall/description but
is NOT iterable -- which is precisely why news.py:165's `for (seen,) in ...`
crashed on Turso. A revert to delegating `for t in self._cur` re-raises here.

The _Conn test uses a REAL in-memory libsql connection (no creds needed), which
is the only way to catch a missing wrapper delegate like rollback -- its absence
crashed the collectors' error-path skips on Turso with AttributeError.

Run:  pytest tests/test_db.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import libsql
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import db  # noqa: E402


class _LibsqlLikeCursor:
    """Mimics a libsql 0.1.x Cursor: fetchone/fetchall/description + lastrowid /
    rowcount, but deliberately NO __iter__. Rows are plain tuples (libsql ignores
    row_factory). Built from a sqlite3 cursor so the column metadata is real."""

    def __init__(self, sqlite_cur):
        self._rows = [tuple(r) for r in sqlite_cur.fetchall()]
        self.description = sqlite_cur.description
        self.lastrowid = sqlite_cur.lastrowid
        self.rowcount = sqlite_cur.rowcount
        self._i = 0

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    def fetchall(self):
        rest = self._rows[self._i:]
        self._i = len(self._rows)
        return rest


def _fixture_cur(query="SELECT a, b FROM t ORDER BY a"):
    # No row_factory: plain tuples out, exactly like the libsql client.
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (a TEXT, b TEXT)")
    conn.execute("INSERT INTO t VALUES ('p', 'q')")
    conn.execute("INSERT INTO t VALUES ('x', 'y')")
    return _LibsqlLikeCursor(conn.execute(query))


def test_raw_libsql_like_cursor_is_not_iterable():
    """Guards the premise: the fake must reproduce libsql's non-iterability, or
    the iteration tests below would pass for the wrong reason."""
    with pytest.raises(TypeError):
        iter(_fixture_cur())


def test_direct_iteration_yields_named_rows():
    """The news.py:165 pattern: iterate the cursor directly via the wrapper."""
    cur = db._Cur(_fixture_cur())
    rows = list(cur)
    assert len(rows) == 2
    assert rows[0]["a"] == "p"  # name access survives direct iteration
    assert rows[0]["b"] == "q"
    assert rows[1]["a"] == "x"


def test_direct_iteration_tuple_unpacks_by_value():
    """Exactly news.py:165: `for (seen,) in conn.execute("SELECT title_norm ...")`.
    A dict-based wrapper would yield the column NAME here, not the value."""
    cur = db._Cur(_fixture_cur("SELECT a FROM t ORDER BY a"))
    seen = [s for (s,) in cur]
    assert seen == ["p", "x"]  # values, not the column name "a"


def test_row_supports_positional_and_name_access():
    row = db._Cur(_fixture_cur()).fetchone()
    assert row["a"] == "p"   # name
    assert row[0] == "p"     # positional, like sqlite3.Row
    assert list(row) == ["p", "q"]  # iteration by value
    assert row.keys() == ["a", "b"]


def test_fetchall_and_fetchone_share_wrapping():
    rows = db._Cur(_fixture_cur()).fetchall()
    assert [r["a"] for r in rows] == ["p", "x"]
    assert db._Cur(_fixture_cur()).fetchone()["b"] == "q"


def test_conn_wrapper_commit_and_rollback_over_real_libsql():
    """_Conn wraps the actual libsql client. rollback() was the missing delegate:
    the collectors' error-path skips (litigation poll-fail litigation.py:287,
    executive.py:203/213, legislation.py:238) call conn.rollback() and crashed on
    Turso with AttributeError -- invisible on stdlib sqlite3, which has rollback.
    Exercise both paths against the real client, no Turso creds needed."""
    conn = db._Conn(libsql.connect(":memory:"))
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()  # DDL committed; table empty

    # rollback path: an uncommitted insert reverts to 0 rows
    conn.execute("INSERT INTO t VALUES (1)")
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0

    # commit path: a committed insert persists
    conn.execute("INSERT INTO t VALUES (2)")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1
    conn.close()


# --- stale-Hrana-stream recovery -------------------------------------------
# Turso drops a server-side Hrana stream when a connection outlives it; the next
# statement raises ValueError: Hrana: ... "stream not found: ...". A real expiry
# can't be forced offline, so a fake raw wraps a real in-memory libsql connection
# and raises that ValueError on demand -- keeping the post-reopen path on the real
# client, as the rollback test does.

_STALE = (
    'Hrana: `api error: `status=404 Not Found, '
    'body={"error":"stream not found: eba5e539:3d21f92"}``'
)


class _FakeRaw:
    """Delegates to a real in-memory libsql connection, but raises the stale-stream
    ValueError on the next execute when `fail_next` is set (once, then clears)."""

    def __init__(self, real):
        self._real = real
        self.fail_next = False

    def execute(self, sql, params=None):
        if self.fail_next:
            self.fail_next = False
            raise ValueError(_STALE)
        return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

    def commit(self):
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()


def test_execute_recovers_from_stale_hrana_stream():
    """A stale stream on the first statement (nothing uncommitted) reopens once and
    the retried statement returns the real result -- the news.py:156 crash case."""
    seeded = libsql.connect(":memory:")
    seeded.execute("CREATE TABLE t (x INTEGER)")
    seeded.execute("INSERT INTO t VALUES (7)")
    seeded.commit()

    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return seeded  # the "fresh" connection after the stream was dropped

    fake = _FakeRaw(libsql.connect(":memory:"))
    fake.fail_next = True
    conn = db._Conn(fake, reopen=reopen)

    # nothing pending -> the stale error triggers exactly one reopen + retry
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1


def test_execute_does_not_retry_when_transaction_pending():
    """With an uncommitted write pending, a stale stream must NOT reopen -- doing so
    would drop the pending write. The error re-raises and reopen is never called."""
    real = libsql.connect(":memory:")
    real.execute("CREATE TABLE t (x INTEGER)")
    real.commit()
    fake = _FakeRaw(real)

    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return real

    conn = db._Conn(fake, reopen=reopen)
    conn.execute("INSERT INTO t VALUES (1)")  # _pending = True, not yet committed

    fake.fail_next = True
    with pytest.raises(ValueError, match="stream not found"):
        conn.execute("INSERT INTO t VALUES (2)")
    assert calls["reopen"] == 0  # safety gate held


def test_execute_propagates_unrelated_valueerror():
    """A ValueError that is not a stale-stream error is never swallowed, and never
    triggers a reconnect -- only the specific Hrana signal does."""
    calls = {"reopen": 0}

    class _Boom:
        def execute(self, sql, params=None):
            raise ValueError("near \"SELCT\": syntax error")

    def reopen():
        calls["reopen"] += 1
        return _Boom()

    conn = db._Conn(_Boom(), reopen=reopen)
    with pytest.raises(ValueError, match="syntax error"):
        conn.execute("SELCT 1")
    assert calls["reopen"] == 0


# --- a transport error mid-statement (Corey, 2026-10-05) --------------------
# The 2026-10-04 06:17Z slot's run died on this, verbatim, at litigation's first read of
# a new case with nothing uncommitted, and the run lost executive, news and state.

_DROP = "Hrana: `http error: `connection closed before message completed``"


class _DropRaw:
    """Delegates to a real in-memory libsql connection, raising `message` on the next
    execute when `fail_next` is set (once, then clears)."""

    def __init__(self, real, message=_DROP):
        self._real = real
        self.message = message
        self.fail_next = False

    def execute(self, sql, params=None):
        if self.fail_next:
            self.fail_next = False
            raise ValueError(self.message)
        return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

    def commit(self):
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()


def _seeded():
    seeded = libsql.connect(":memory:")
    seeded.execute("CREATE TABLE t (x INTEGER)")
    seeded.execute("INSERT INTO t VALUES (7)")
    seeded.commit()
    return seeded


def test_a_mid_query_drop_with_nothing_uncommitted_reopens_retries_once_and_says_so(capsys):
    assert db._is_transport_error(ValueError(_DROP))
    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return _seeded()

    fake = _DropRaw(libsql.connect(":memory:"))
    fake.fail_next = True
    conn = db._Conn(fake, reopen=reopen)
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1
    err = capsys.readouterr().err
    assert "db: a statement hit a transport error with nothing uncommitted" in err
    assert "connection closed before message completed" in err and "retrying it once" in err


def test_a_mid_query_drop_whose_retry_fails_raises_the_second_failure():
    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        again = _DropRaw(_seeded(), message="Hrana: `http error: `connection reset by peer``")
        again.fail_next = True
        return again

    fake = _DropRaw(libsql.connect(":memory:"))
    fake.fail_next = True
    conn = db._Conn(fake, reopen=reopen)
    with pytest.raises(ValueError, match="connection reset by peer"):
        conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 1                 # once: the second failure is not retried


def test_a_mid_query_drop_with_a_write_uncommitted_raises_without_a_reopen():
    real = libsql.connect(":memory:")
    real.execute("CREATE TABLE t (x INTEGER)")
    real.commit()
    fake = _DropRaw(real)
    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return real

    conn = db._Conn(fake, reopen=reopen)
    conn.execute("INSERT INTO t VALUES (1)")    # _pending = True, not yet committed
    fake.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("INSERT INTO t VALUES (2)")
    assert calls["reopen"] == 0                 # the uncommitted write is never silently dropped


def test_a_stale_stream_retries_quietly(capsys):
    fake = _DropRaw(libsql.connect(":memory:"), message=_STALE)
    fake.fail_next = True
    conn = db._Conn(fake, reopen=_seeded)
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert capsys.readouterr().err == ""


# --- the read guard: a read never shuts the reopen guard (Corey, 2026-12-20) -----
# Before the ruling every statement that ran set _pending, and one that raised left it
# as it was, so a caller that reads and never commits shut the guard at its first
# SELECT, and 50448413925's export died on a drop with no reopen. The workstation
# probe of 2026-12-20 played it: a drop on the first statement reopened, and a drop
# after one SELECT raised with no reopen and nothing on stderr. The first two tests
# are the ruling's two cases.


def _guarded(fake, reopen_to=None):
    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return reopen_to() if reopen_to else _seeded()

    return db._Conn(fake, reopen=reopen), calls


def test_a_drop_after_a_select_reopens_and_retries_once_and_says_so(capsys):
    fake = _DropRaw(_seeded())
    conn, calls = _guarded(fake)
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert conn._pending is False
    fake.fail_next = True
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1
    assert conn._pending is False
    err = capsys.readouterr().err
    assert "db: a statement hit a transport error with nothing uncommitted" in err
    assert "connection closed before message completed" in err and "retrying it once" in err


def test_a_drop_after_an_insert_raises_without_a_reopen():
    real = _seeded()
    fake = _DropRaw(real)
    conn, calls = _guarded(fake, lambda: real)
    conn.execute("INSERT INTO t VALUES (1)")
    assert conn._pending is True
    fake.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 0                 # the uncommitted INSERT is never dropped


def test_a_first_write_drop_reopens_retries_once_and_keeps_the_guard_on(capsys):
    fresh = _DropRaw(_seeded())
    fake = _DropRaw(_seeded())
    conn, calls = _guarded(fake, lambda: fresh)
    fake.fail_next = True
    conn.execute("INSERT INTO t VALUES (1)")
    assert calls["reopen"] == 1
    assert conn._pending is True                # the retried INSERT is uncommitted
    assert "retrying it once" in capsys.readouterr().err
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2
    fresh.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 1


def test_a_first_write_whose_retry_drops_too_raises_with_the_guard_on():
    """Corey, 2026-12-25: a first write drops with nothing pending, the reopen succeeds,
    and the retry drops too. The error raises, reopen ran once, and the guard is on."""
    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        again = _DropRaw(_seeded(), message="Hrana: `http error: `connection reset by peer``")
        again.fail_next = True
        return again

    fake = _DropRaw(_seeded())
    fake.fail_next = True
    conn = db._Conn(fake, reopen=reopen)
    with pytest.raises(ValueError, match="connection reset by peer"):
        conn.execute("INSERT INTO t VALUES (1)")
    assert calls["reopen"] == 1
    assert conn._pending is True


def test_a_write_that_raises_holds_the_guard_over_its_open_transaction():
    """A failed write leaves the driver's implicit BEGIN open, so it shuts the guard as a
    write that ran does, through the reads after it."""
    real = libsql.connect(":memory:")
    real.execute("CREATE TABLE u (k INTEGER PRIMARY KEY)")
    real.execute("INSERT INTO u VALUES (1)")
    real.commit()
    fake = _DropRaw(real)
    conn, calls = _guarded(fake, lambda: real)
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute("INSERT INTO u VALUES (1)")
    assert conn._pending is True
    conn.execute("SELECT k FROM u")
    fake.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("SELECT k FROM u")
    assert calls["reopen"] == 0


@pytest.mark.parametrize("sql", [
    "WITH c AS (SELECT 1 AS v) SELECT v FROM c",
    "PRAGMA foreign_keys",
    "-- note\nSELECT 1",
    "/* note */ SELECT 1",
    "EXPLAIN SELECT 1",
    "VALUES (1)",
    "BEGIN",
])
def test_a_statement_the_code_cant_place_counts_as_a_write(sql):
    real = _seeded()
    fake = _DropRaw(real)
    conn, calls = _guarded(fake, lambda: real)
    conn.execute(sql)
    assert conn._pending is True
    fake.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 0


@pytest.mark.parametrize("sql", ["select x from t", "\n        SELECT x\n        FROM t",
                                 "SELECT(1)"])
def test_a_read_placed_through_its_spelling_leaves_the_guard_open(sql):
    fake = _DropRaw(_seeded())
    conn, calls = _guarded(fake)
    conn.execute(sql)
    assert conn._pending is False
    fake.fail_next = True
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1


@pytest.mark.parametrize("sql, can_write", [
    ("SELECTED", True), ("SELECTX 1", True), ("INSERT INTO t VALUES (1)", True),
    ("SELECT(1)", False), ("  select 1", False), ("SELECT x FROM t", False),
])
def test_can_write_reads_the_first_word(sql, can_write):
    """A SELECT-plus-word-character statement never runs, so through execute the word
    boundary shows only as _pending after a statement SQLite rejects. It's read directly
    here."""
    assert db._can_write(sql) is can_write


def test_the_guard_stays_shut_through_reads_until_a_commit():
    real = _seeded()
    fake = _DropRaw(real)
    conn, calls = _guarded(fake, lambda: real)
    conn.execute("INSERT INTO t VALUES (1)")
    conn.execute("SELECT x FROM t")
    conn.execute("SELECT COUNT(*) FROM t")
    assert conn._pending is True
    fake.fail_next = True
    with pytest.raises(ValueError, match="connection closed before message completed"):
        conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 0
    conn.commit()
    assert conn._pending is False
    fake.fail_next = True
    conn.execute("SELECT x FROM t")
    assert calls["reopen"] == 1


def test_a_stale_stream_after_a_select_retries_quietly(capsys):
    fake = _DropRaw(_seeded(), message=_STALE)
    conn, calls = _guarded(fake)
    conn.execute("SELECT x FROM t")
    fake.fail_next = True
    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1
    assert capsys.readouterr().err == ""


def test_executescript_turns_the_guard_on():
    conn = db._Conn(libsql.connect(":memory:"), reopen=_seeded)
    conn.executescript("CREATE TABLE z (a INTEGER);")
    assert conn._pending is True


# --- transient transport failures at establishment --------------------------
# The other half of the Turso failure space, and deliberately a separate
# mechanism from the stale stream above: a 502 from the platform edge, raised
# before a usable connection exists. Verbatim from the three runs it killed
# (08-06 23:46Z, 08-07 01:58Z, 08-07 06:56Z), all at _apply_migrations' first
# statement inside init_db().

_BAD_GATEWAY = "Hrana: api error: status=502 Bad Gateway, upstream forward failed"

# Captured at import, before any test patches libsql.connect. The fakes below build
# REAL in-memory connections to delegate to, and calling the patched name to do that
# would recurse into the fake itself.
_REAL_CONNECT = libsql.connect


def _mem():
    return _REAL_CONNECT(":memory:")


class _Raw502:
    """A raw connection whose first statement raises the observed 502 when `fail`
    is set; otherwise delegates to a real in-memory libsql connection. Counts its
    own close() calls, since closing the dead connection before the retry is part
    of the contract."""

    def __init__(self, real, fail=False):
        self._real = real
        self._fail = fail
        self.closed = 0

    def execute(self, sql, params=None):
        if self._fail:
            raise ValueError(_BAD_GATEWAY)
        return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

    def executescript(self, script):
        return self._real.executescript(script)

    def commit(self):
        return self._real.commit()

    def close(self):
        self.closed += 1


def _remote_env(monkeypatch):
    """Route db._remote_url down the Turso branch without a real database."""
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://fake-psephos.turso.io")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "not-a-real-token")


def _capture_sleeps(monkeypatch):
    """Record the ladder instead of serving it -- the suite must not sleep 10.5s."""
    slept = []
    monkeypatch.setattr(db.time, "sleep", lambda s: slept.append(s))
    return slept


def _fake_connect(monkeypatch, factory):
    """Patch libsql.connect with `factory(n)`, n being the 1-based call number.
    Returns the call counter so a test can assert how many attempts were made."""
    calls = {"n": 0}

    def fake(database=None, auth_token=None):
        calls["n"] += 1
        return factory(calls["n"])

    monkeypatch.setattr(db.libsql, "connect", fake)
    return calls


def test_connect_retries_a_transient_transport_failure(monkeypatch):
    """A 502 on the establishing PRAGMA sleeps once and the retry returns a usable
    connection -- the run survives a blip instead of dying at import."""
    _remote_env(monkeypatch)
    slept = _capture_sleeps(monkeypatch)
    opened = []

    def factory(n):
        raw = _Raw502(_mem(), fail=(n == 1))
        opened.append(raw)
        return raw

    calls = _fake_connect(monkeypatch, factory)

    conn = db.connect()
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0

    assert calls["n"] == 2          # one failed establishment, one that worked
    assert slept == [1.5]           # first rung only
    assert opened[0].closed == 1    # the dead connection was closed before the retry


def test_transport_retry_gives_up_after_four_attempts_and_raises_the_real_error(monkeypatch):
    """The ladder is bounded: four attempts, three sleeps, ~10.5s, and then the
    underlying error propagates as itself -- not as None, and not wrapped."""
    _remote_env(monkeypatch)
    slept = _capture_sleeps(monkeypatch)
    calls = _fake_connect(monkeypatch, lambda n: _Raw502(_mem(), fail=True))

    with pytest.raises(ValueError, match="502 Bad Gateway"):
        db.connect()

    assert calls["n"] == 4
    assert slept == [1.5, 3.0, 6.0]
    assert sum(slept) == 10.5


def test_transport_retry_does_not_retry_a_non_transport_error(monkeypatch):
    """Only the transport family gets the ladder. Anything else raises on the first
    attempt with no sleep -- a syntax error must not cost 10.5s per statement."""
    _remote_env(monkeypatch)
    slept = _capture_sleeps(monkeypatch)

    class _Broken:
        def execute(self, sql, params=None):
            raise ValueError('near "PRAGMA": syntax error')

        def close(self):
            pass

    calls = _fake_connect(monkeypatch, lambda n: _Broken())

    with pytest.raises(ValueError, match="syntax error"):
        db.connect()

    assert calls["n"] == 1
    assert slept == []


def test_init_db_retries_the_transport_failure_at_the_migration_probe(tmp_path, monkeypatch):
    """The failure site as observed: db.py's _apply_migrations, not libsql.connect.

    libsql.connect() is lazy, so the 502 surfaced on the first statement of the
    migration probe. A retry wrapped around the connect alone would have retried
    nothing; this asserts the whole bootstrap is the unit that repeats."""
    schema = tmp_path / "mini.sql"
    schema.write_text(
        "PRAGMA journal_mode = WAL;\nCREATE TABLE IF NOT EXISTS t (x INTEGER);\n",
        encoding="utf-8")

    _remote_env(monkeypatch)
    # A `file:` URL keeps the Turso branch, and its schema batch runs locally on the fake's
    # connection, where a libsql:// URL would post it to a pipeline. The pipeline's own
    # ladder is in tests/test_schema_bootstrap.py.
    monkeypatch.setenv("TURSO_DATABASE_URL", "file:fake-psephos.db")
    slept = _capture_sleeps(monkeypatch)
    opened = []

    def factory(n):
        raw = _Raw502(_mem(), fail=(n == 1))
        opened.append(raw)
        return raw

    calls = _fake_connect(monkeypatch, factory)

    db.init_db(schema=str(schema))   # no path -> remote branch, per _remote_url

    assert calls["n"] == 2
    assert slept == [1.5]
    assert opened[0].closed == 1     # dead connection closed before the retry
    # ... and the retry actually applied the schema on the second connection.
    assert opened[1].execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_reset_inherits_the_transport_ladder(monkeypatch):
    """The second call site, and the one with the wider blast radius: reset() (the
    remote arm of db.recover) rebuilds mid-run, so a rebuild landing inside a blip
    must take the ladder too rather than failing outright."""
    _remote_env(monkeypatch)
    slept = _capture_sleeps(monkeypatch)

    # 1st: the original connection. 2nd: a rebuild that lands in the blip. 3rd: the
    # rebuild that succeeds.
    calls = _fake_connect(
        monkeypatch, lambda n: _Raw502(_mem(), fail=(n == 2)))

    conn = db.connect()
    assert calls["n"] == 1
    conn.execute("CREATE TABLE t (x INTEGER)")   # _pending = True

    db.recover(conn)                             # -> reset() -> reopen, mid-blip

    assert calls["n"] == 3
    assert slept == [1.5]
    assert conn._pending is False
    conn.execute("SELECT 1")                     # the rebuilt connection is live


def test_stale_stream_is_not_a_transport_error_and_keeps_the_single_retry_path(monkeypatch):
    """The two mechanisms must stay separate, asserted in both directions against
    the real strings. A stale stream is not fixed by sleeping (the connection is
    gone; only a reopen helps) and a 502 is not fixed by one immediate retry."""
    assert db._is_transport_error(ValueError(_STALE)) is False
    assert "stream not found" not in _BAD_GATEWAY.lower()
    # The 404 in the stale message is the near miss the `status=` prefixes exist for.
    assert "status=404" in _STALE

    # And the stale path still behaves as it did: one reopen, no ladder, no sleep.
    slept = _capture_sleeps(monkeypatch)
    seeded = libsql.connect(":memory:")
    seeded.execute("CREATE TABLE t (x INTEGER)")
    seeded.execute("INSERT INTO t VALUES (7)")
    seeded.commit()

    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return seeded

    fake = _FakeRaw(libsql.connect(":memory:"))
    fake.fail_next = True
    conn = db._Conn(fake, reopen=reopen)

    assert conn.execute("SELECT x FROM t").fetchone()["x"] == 7
    assert calls["reopen"] == 1
    assert slept == []


# --- db.recover: the shared per-item recovery helper ------------------------
# recover() is what collectors' handlers call instead of a bare rollback(). On a
# raw sqlite3 connection (local dev, and tests) it falls through to rollback();
# on a _Conn it takes reset(), which rebuilds the connection rather than rolling
# back a stream that may already be dead.


def test_recover_on_local_sqlite_rolls_back_without_raising():
    """No reset attr -> recover() falls through to rollback(), discarding the open
    transaction, and never raises. This is the local-dev / test path."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.execute("INSERT INTO t VALUES (1)")  # uncommitted
    db.recover(conn)                          # -> rollback()
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_recover_on_conn_takes_reset_path_and_clears_pending():
    """A _Conn has reset(), so recover() rebuilds the connection: _pending clears
    and the connection is usable afterward."""
    seeded = libsql.connect(":memory:")
    seeded.execute("CREATE TABLE t (x INTEGER)")
    seeded.commit()

    calls = {"reopen": 0}

    def reopen():
        calls["reopen"] += 1
        return seeded

    conn = db._Conn(libsql.connect(":memory:"), reopen=reopen)
    conn.execute("CREATE TABLE t (x INTEGER)")   # _pending = True
    assert conn._pending is True

    db.recover(conn)                             # -> reset() -> reopen
    assert calls["reopen"] == 1
    assert conn._pending is False
    # the rebuilt connection is live and queryable
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_recover_survives_a_raising_rollback():
    """The one that matters: on a _Conn whose underlying rollback() raises (a dead
    Hrana stream), recover() must NOT propagate -- reset() rebuilds and never touches
    the dead rollback -- where a bare conn.rollback() WOULD raise."""

    class _DeadRollback:
        def rollback(self):
            raise ValueError(_STALE)
        def close(self):
            pass

    conn = db._Conn(_DeadRollback(), reopen=lambda: libsql.connect(":memory:"))
    conn._pending = True

    # bare rollback() propagates the dead-stream error ...
    with pytest.raises(ValueError, match="stream not found"):
        conn.rollback()
    # ... but recover() takes the reset path and survives.
    db.recover(conn)
    assert conn._pending is False


def test_migration_adds_status_checked_at_to_a_legacy_cases_table(tmp_path):
    """A `cases` table that predates the column gets it on the next init_db().

    This is the mechanism the production cron relies on: `_apply_migrations` runs
    BEFORE the schema's statements, and every collector main() calls init_db(),
    so Turso takes the column on the next scheduled run with no hand-run ALTER.
    Asserted on a table built WITHOUT the column rather than on a fresh schema --
    a fresh db gets it from the CREATE and would pass even if _MIGRATIONS were
    empty, which is the whole failure this test exists to catch.

    (First migration test in the suite; entries_synced_at and superseded_by were
    added without one.)"""
    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(path)
    legacy.execute(
        "CREATE TABLE cases (case_id TEXT PRIMARY KEY, caption TEXT NOT NULL, status TEXT)")
    legacy.execute("INSERT INTO cases VALUES ('72053306', 'US v. RAFFENSPERGER', 'terminated')")
    legacy.commit()
    legacy.close()

    cols = lambda p: [r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(cases)")]
    assert "status_checked_at" not in cols(path)

    db.init_db(str(path))

    assert "status_checked_at" in cols(path)
    # The migration is an ALTER, not a rebuild: existing rows and values survive it,
    # and the new column reads NULL -- which is what makes every row due on the
    # first refresh pass.
    row = sqlite3.connect(path).execute(
        "SELECT status, status_checked_at FROM cases WHERE case_id = '72053306'").fetchone()
    assert row == ("terminated", None)


def test_migration_adds_state_to_a_legacy_cases_table(tmp_path):
    """Same mechanism as the test above, for `cases.state` (handoff 53).

    Written separately rather than folded in, because the two columns reach production
    by the same route but mean different things on arrival: a NULL `status_checked_at`
    makes a row DUE, while a NULL `state` makes a row INVISIBLE to a per-state view.
    The second failure is silent -- a grid renders 30 cells instead of 31 and nothing
    errors -- so the ALTER landing on the live Turso table is the only thing standing
    between the column and a hole nobody would be told about.

    Asserted against a table built WITHOUT the column: a fresh schema would gain it
    from the CREATE and pass even with _MIGRATIONS empty."""
    path = tmp_path / "legacy_state.db"
    legacy = sqlite3.connect(path)
    legacy.execute(
        "CREATE TABLE cases (case_id TEXT PRIMARY KEY, caption TEXT NOT NULL, status TEXT)")
    legacy.execute("INSERT INTO cases VALUES ('71453026', 'US v. PENNSYLVANIA', 'terminated')")
    legacy.commit()
    legacy.close()

    cols = lambda p: [r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(cases)")]
    assert "state" not in cols(path)

    db.init_db(str(path))

    assert "state" in cols(path)
    # ALTER, not rebuild: the row survives and the new column reads NULL. This row is
    # one of the six the collector can never reach -- W.D. Pa. dropped out of the
    # tracker when its appeal was docketed -- so NULL here is exactly the state the
    # backfill exists to clear.
    row = sqlite3.connect(path).execute(
        "SELECT status, state FROM cases WHERE case_id = '71453026'").fetchone()
    assert row == ("terminated", None)


# --------------------------------------------------------------------------- #
# Connection provenance (handoff 81)
#
# A `.env` file on disk is not the environment. A script that connects without
# calling config.load_env() gets the LOCAL fallback and reads a stale database
# while looking exactly like a production read -- measured 2026-08-15, when an
# ad-hoc query reported 12 news items against production's 87. What exposed it
# was an unrelated missing table raising sqlite3.OperationalError, an accident of
# which query happened to run first; a single-query session has no such accident
# available. So the backend has to be nameable from the connection itself.
# --------------------------------------------------------------------------- #
def test_backend_names_the_connection_not_the_environment(monkeypatch, tmp_path):
    """The discriminator is the object. Asking the env instead is what fails --
    it reports intent, and intent is the thing that goes wrong."""
    local = db.connect(str(tmp_path / "t.db"))
    assert db.backend(local) == "sqlite"
    local.close()

    # Env set AFTER the local connection exists: the connection is still local, and
    # backend() must still say so. An env-based check would now answer "turso".
    _remote_env(monkeypatch)
    local2 = db.connect(str(tmp_path / "t2.db"))
    assert db.backend(local2) == "sqlite"
    local2.close()

    assert db.backend(db._Conn(_mem())) == "turso"


def test_require_remote_refuses_to_answer_from_the_local_fallback(tmp_path):
    """A wrong number that looks right is the failure being removed, so this raises
    rather than returning something plausible."""
    local = db.connect(str(tmp_path / "t.db"))
    with pytest.raises(RuntimeError, match="requires the remote Turso database"):
        db.require_remote(local, "the orphan alarm")
    # The message has to name the fix, not just the fault.
    try:
        db.require_remote(local)
    except RuntimeError as exc:
        assert "config.load_env()" in str(exc)
    local.close()
    db.require_remote(db._Conn(_mem()))          # remote passes, silently


def test_the_accidental_fallback_announces_itself(monkeypatch, tmp_path, capsys):
    """No path and no URL means the caller wanted whatever connect() gives and got
    the local file. That is the trap, so it prints -- to stderr, where the
    collectors' other diagnostics go."""
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    Path("data").mkdir()
    conn = db.connect()
    err = capsys.readouterr().err
    assert "no TURSO_DATABASE_URL" in err and "NOT production" in err
    assert "config.load_env()" in err
    conn.close()


def test_an_explicitly_local_connection_stays_quiet(tmp_path, capsys):
    """An explicit path means local was ASKED for -- every test in this suite and
    all offline dev. Warning there would train the reader to ignore the line that
    matters, which is the only thing that makes the warning above worth having."""
    conn = db.connect(str(tmp_path / "t.db"))
    assert capsys.readouterr().err == ""
    conn.close()


# --- a read-only token, and the code field that identifies its refusal -------------
# audit.yml maps TURSO_AUTH_TOKEN to a READ-ONLY secret, so the audit cannot write
# even if the tool one day tried to. Its first scheduled run (2026-09-08) died before
# reading a row: Turso counts `PRAGMA foreign_keys = ON` as a write, and that PRAGMA
# is on the connect path, so the mapping made the database unreachable rather than
# merely unwritable. These pin the tolerated path AND its discriminator.

_BLOCKED = """Hrana: `stream error: `Error { message: "Operation was blocked: SQL write operations are forbidden (current session doesn't have write permission)", code: "BLOCKED" }`"""

# Same prose, different code. Must NOT be treated as a read-only refusal.
_WORDING_ONLY = """Hrana: `stream error: `Error { message: "Operation was blocked: SQL write operations are forbidden (current session doesn't have write permission)", code: "SQLITE_BUSY" }`"""

# Same code, wording Turso has never shipped. MUST be treated as one -- this is the
# whole point of reading the field instead of the sentence.
_CODE_ONLY = """Hrana: `stream error: `Error { message: "no.", code: "BLOCKED" }`"""


class _RawReadOnly:
    """A raw connection behind a read-only token: the establishing PRAGMA comes back
    refused, everything else delegates to a real in-memory libsql connection."""

    def __init__(self, real, error=_BLOCKED, probe_error=None):
        self._real = real
        self._error = error
        self._probe_error = probe_error
        self.closed = 0
        self.seen = []

    def execute(self, sql, params=None):
        self.seen.append(sql)
        if sql.upper().startswith("PRAGMA"):
            raise ValueError(self._error)
        if self._probe_error is not None and sql == "SELECT 1":
            raise ValueError(self._probe_error)
        return self._real.execute(sql, params) if params is not None else self._real.execute(sql)

    def commit(self):
        return self._real.commit()

    def close(self):
        self.closed += 1


def test_a_read_only_token_connects_with_foreign_keys_unenforced(monkeypatch):
    """The refusal is tolerated and SELECT 1 takes over as the establishment probe.
    Foreign keys constrain writes, so a session that cannot write needs none."""
    _remote_env(monkeypatch)
    raws = []

    def factory(_n):
        raw = _RawReadOnly(_mem())
        raws.append(raw)
        return raw

    calls = _fake_connect(monkeypatch, factory)
    conn = db.connect()

    assert conn.fk_enforced is False
    assert raws[0].seen == ["PRAGMA foreign_keys = ON", "SELECT 1"]
    assert calls["n"] == 1, "BLOCKED is not a transport error and must not retry"
    assert raws[0].closed == 0, "the connection is usable and must not be closed"
    assert conn.execute("SELECT 1").fetchone()[0] == 1
    conn.close()


def test_the_read_only_branch_reads_the_code_field_not_the_wording(monkeypatch):
    """Turso's prose is not an interface. A reworded message carrying code BLOCKED is
    still a read-only refusal; the same sentence under a different code is not, and
    must propagate rather than silently yielding an unenforced connection."""
    _remote_env(monkeypatch)

    _fake_connect(monkeypatch, lambda _n: _RawReadOnly(_mem(), error=_CODE_ONLY))
    conn = db.connect()
    assert conn.fk_enforced is False
    conn.close()

    raws = []

    def factory(_n):
        raw = _RawReadOnly(_mem(), error=_WORDING_ONLY)
        raws.append(raw)
        return raw

    _fake_connect(monkeypatch, factory)
    with pytest.raises(ValueError, match="SQLITE_BUSY"):
        db.connect()
    assert raws[0].closed == 1, "a genuine failure still closes the dead connection"


def test_a_read_only_connection_whose_probe_fails_still_raises(monkeypatch):
    """Tolerating the PRAGMA does not mean tolerating a dead connection. If SELECT 1
    cannot run either, establishment failed and says so."""
    _remote_env(monkeypatch)
    raws = []

    def factory(_n):
        raw = _RawReadOnly(_mem(), probe_error="Hrana: something else entirely")
        raws.append(raw)
        return raw

    _fake_connect(monkeypatch, factory)
    with pytest.raises(ValueError, match="something else entirely"):
        db.connect()
    assert raws[0].closed == 1


def test_reset_rebuilds_a_read_only_connection(monkeypatch):
    """_open now returns (raw, fk_enforced), so `reopen` must unwrap it. Left as the
    bare pair, self._raw becomes a tuple and every later statement dies -- mid-run,
    inside the recovery path, which is the worst place to find out."""
    _remote_env(monkeypatch)
    calls = _fake_connect(monkeypatch, lambda _n: _RawReadOnly(_mem()))
    conn = db.connect()

    conn.reset()

    assert calls["n"] == 2
    assert conn.fk_enforced is False
    assert conn.execute("SELECT 1").fetchone()[0] == 1
    conn.close()


def test_write_helpers_refuse_on_an_unenforced_connection(monkeypatch):
    """The server would refuse these anyway. Refusing here is what stops a future
    writer inheriting the read-only fallback and reading the refusal as a connection
    fault three layers down, naming a PRAGMA it never wrote."""
    _remote_env(monkeypatch)
    _fake_connect(monkeypatch, lambda _n: _RawReadOnly(_mem()))
    conn = db.connect()

    with pytest.raises(RuntimeError, match="READ-ONLY"):
        db.upsert(conn, "cases", {"id": 1, "court": "x"}, "id")
    with pytest.raises(RuntimeError, match="READ-ONLY"):
        db.insert_ignore(conn, "items", {"id": 1})

    conn.close()


def test_write_helpers_pass_on_an_enforcing_connection(tmp_path):
    """A local sqlite3.Connection carries no fk_enforced attribute and applies the
    PRAGMA successfully, so the getattr default is what keeps it writing."""
    conn = db.connect(str(tmp_path / "t.db"))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")

    db.upsert(conn, "t", {"id": 1, "v": "a"}, "id")
    assert db.insert_ignore(conn, "t", {"id": 2, "v": "b"}) is True
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2
    conn.close()


# --------------------------------------------------------------------------- #
# R1: under the CI flag, no local fallback (2026-09-28)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("url", ["", "   ", "file:data/psephos.db", "data/psephos.db",
                                 "http://127.0.0.1:8080", ":memory:"])
def test_the_ci_flag_refuses_an_empty_or_local_url_before_touching_anything(
        monkeypatch, tmp_path, url):
    """Every entry point's first database call is init_db() or connect(), and both
    resolve the URL through _remote_url. Under the flag an empty or local URL raises
    there -- before a local file exists and before any request -- and the message names
    the variable, never its value."""
    monkeypatch.setenv("PSEPHOS_REQUIRE_REMOTE", "1")
    monkeypatch.setenv("TURSO_DATABASE_URL", url)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "psephos.db"))
    for call in (db.init_db, db.connect):
        with pytest.raises(RuntimeError, match="requires the remote Turso database") as exc:
            call()
        assert "TURSO_DATABASE_URL" in str(exc.value)
        if url.strip():
            assert url.strip() not in str(exc.value)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("url", ["libsql://example-db.turso.io", "https://example-db.turso.io",
                                 "wss://example-db.turso.io", "LIBSQL://EXAMPLE"])
def test_the_ci_flag_passes_a_remote_url(monkeypatch, url):
    monkeypatch.setenv("PSEPHOS_REQUIRE_REMOTE", "1")
    monkeypatch.setenv("TURSO_DATABASE_URL", url)
    assert db._remote_url(None) == url


def test_without_the_flag_the_fallback_is_unchanged(monkeypatch):
    """Local dev and the tests keep the fallback; only a job that sets the flag loses it."""
    monkeypatch.delenv("PSEPHOS_REQUIRE_REMOTE", raising=False)
    monkeypatch.setenv("TURSO_DATABASE_URL", "")
    assert db._remote_url(None) is None
    assert db._remote_url("x.db") is None          # an explicit path is always local


def test_an_explicit_path_stays_local_even_under_the_flag(monkeypatch):
    """Tests and offline tools pass a path and asked for local on purpose."""
    monkeypatch.setenv("PSEPHOS_REQUIRE_REMOTE", "1")
    monkeypatch.setenv("TURSO_DATABASE_URL", "")
    assert db._remote_url("x.db") is None


def test_collect_yml_sets_the_flag_for_the_whole_job():
    """The flag must sit at job level, so the export and heartbeat steps carry it too,
    not only the collectors step."""
    import yaml
    wf = yaml.safe_load((Path(__file__).resolve().parent.parent / ".github" / "workflows"
                         / "collect.yml").read_text(encoding="utf-8"))
    assert wf["jobs"]["collect"]["env"]["PSEPHOS_REQUIRE_REMOTE"] == "1"
