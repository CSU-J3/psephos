"""Database access for psephos: dual-backend (Turso/libSQL or local SQLite).

`schema.sql` is the source of truth. `init_db()` applies it through Python so
local dev on Windows needs no `sqlite3` CLI; the schema is idempotent
(CREATE TABLE IF NOT EXISTS), so re-running is safe.

Backend selection (both connect() and init_db()):
  - an explicit `path` argument  -> local SQLite (stdlib sqlite3). Tests and
    offline dev always take this branch, so the suite stays deterministic.
  - no path + TURSO_DATABASE_URL set in the env -> remote Turso over libSQL.
  - no path + no env -> local SQLite at DB_PATH (offline dev fallback).

The libSQL client returns plain tuples and ignores `row_factory`, so the remote
backend is wrapped (_Conn/_Cur/_Row) to preserve sqlite3.Row semantics -- name
access (`row["col"]`), positional/iteration access by value, direct cursor
iteration -- and the `cur.lastrowid` / `cur.rowcount` contract the collectors and
export rely on. The wrapper is the ONLY remote-specific code on the connection path;
collectors, export, and tests are unchanged. The other is `batch` (2026-12-13), which
posts a list of statements to Turso's pipeline endpoint as one request and runs them
in order on a local connection. See requirements.txt for why the libsql version is
pinned exactly.
"""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import libsql
import requests

import common
import config
import scrub

DB_PATH = "data/psephos.db"
SCHEMA_PATH = "schema.sql"


# --- transient transport failures at connection establishment ---------------
# Turso is a managed platform in front of the database and its edge can fail a
# connection outright. Three consecutive runs -- 08-06 23:46Z, 08-07 01:58Z,
# 08-07 06:56Z -- died on
#     Hrana: api error: status=502 Bad Gateway, upstream forward failed
# raised from the FIRST statement inside init_db's _apply_migrations, before any
# collector ran and before any connection existed. db.recover and the whole
# _pending/reopen machinery below cannot reach that by construction: there is
# nothing to reset. The next scheduled run six hours later succeeded unaided
# every time, which is what a transient platform blip looks like, so a bounded
# retry at establishment is the entire fix.
#
# State the residual honestly. All three failures were at a dedicated
# schema-bootstrap STEP whose unguarded connection ran seconds before the
# collectors; `2eec868` removed that step on 08-08 (see the comment in
# `.github/workflows/collect.yml`). There are ZERO observed failures at the six
# per-collector init_db() calls or at connect()'s PRAGMA, which are what this
# guards. It is insurance and an instrument -- the retry's stderr line is how a
# survived blip becomes visible -- not the repair of a measured defect.
#
# Deliberately distinct from the stale-stream family in _Conn.execute below.
# That one is a 404 "stream not found" on an ESTABLISHED connection, handled by
# a single reopen-and-retry gated on _pending; a stale stream is not fixed by
# sleeping and a 502 is not fixed by one immediate retry. The two must not
# converge, so the predicate below must never match a stale-stream message and
# tests/test_db.py asserts exactly that against the real string. Since 2026-10-05
# a transport error on an ESTABLISHED connection takes that same single reopen and
# retry, under the same _pending gate (Corey, after the 2026-10-04 06:17Z slot), and
# its reopen climbs this ladder; the stale stream is still told apart first.
_TRANSPORT_ERRORS = (
    # Match `status=`, never the bare number: a Hrana stream id is hex and could
    # contain "502" on its own, which would misroute a stale stream to this path.
    "status=502", "status=503", "status=504",
    "bad gateway", "service unavailable", "gateway timeout",
    "upstream forward failed",
    "connection reset", "connection refused", "connection closed",
    "timed out",
)

# Three sleeps, ~10.5s of ladder, four attempts. Short on purpose: connect()
# hands this same ladder to `reopen`, so under a sustained outage every failing
# statement can cost 10.5s and a per-item handler's recover() another -- and
# state.py iterates 484 bills. `collect.yml` bounds the job at 30 minutes as the
# backstop for exactly that amplification.
_CONNECT_BACKOFF = (1.5, 3.0, 6.0)


def _is_transport_error(exc: BaseException) -> bool:
    # A pipeline request's transport failure is one by its type: `batch` raises it scrubbed,
    # and init_db's schema batch hands it up to the ladder as it came (_apply_schema). A
    # refusal is never one by its type, though its text quotes the server's, which can read
    # "timed out" or "connection closed" like a transport failure.
    if isinstance(exc, _PipelineTransport):
        return True
    if isinstance(exc, (BatchError, SchemaError)):
        return False
    text = str(exc).lower()
    return any(sig in text for sig in _TRANSPORT_ERRORS)


# --- a read-only token's refusal --------------------------------------------
# Turso enforces a read-only auth token by BLOCKING write statements, and it counts
# `PRAGMA foreign_keys = ON` among them. Because that PRAGMA is on the connect path,
# the refusal arrives as a failure to ESTABLISH rather than as a failed write:
#
#   ValueError: Hrana: `stream error: `Error { message: "Operation was blocked: SQL
#   write operations are forbidden (current session doesn't have write permission)",
#   code: "BLOCKED" }``
#
# THE DISCRIMINATOR IS THE CODE FIELD, NEVER THE MESSAGE. "Operation was blocked:
# SQL write operations are forbidden" is Turso's prose, and prose is not an
# interface -- it can be reworded in a point release with no version bump and no
# symptom here beyond connections that quietly stop working. `code` is the field the
# protocol defines. This client hands it to us inside a serialized error rather than
# as an attribute, so what follows extracts THAT FIELD from the serialization; it
# does not match against the wording sitting beside it. A future client exposing
# `.code` directly is preferred, and is tried first.
_BLOCKED_CODE = re.compile(r'\bcode:\s*"BLOCKED"')


def _is_write_forbidden(exc: BaseException) -> bool:
    """Did the server refuse this statement because the session cannot write?"""
    code = getattr(exc, "code", None)
    if isinstance(code, str):
        return code.strip().upper() == "BLOCKED"
    return _BLOCKED_CODE.search(str(exc)) is not None


def _close_quietly(raw) -> None:
    """Close a connection we are done with, swallowing whatever close() raises.

    On the failure path the connection is already known-bad, and a close() that
    fails with ANY type would mask the transport error we are about to retry --
    precisely what this exists to prevent. The breadth is the point, not an
    oversight: narrowing it to the type seen once would reintroduce the mask."""
    try:
        raw.close()
    except Exception:
        pass


def _retry_transport(attempt, what: str):
    """Run `attempt`, retrying it on a transient transport failure.

    `attempt` must be idempotent, and both call sites are: open a connection, or
    apply guarded ADD COLUMNs and then a schema of IF NOT EXISTS tables and indexes and
    views dropped and made again, as one transaction. Anything that is not a transport
    failure propagates on the first try, untouched.

    The final attempt sits OUTSIDE the loop so its exception is raised by the
    call itself with its own traceback; a `raise last` after the loop types as
    Optional and re-raises a stale exception object."""
    for i, delay in enumerate(_CONNECT_BACKOFF, start=1):
        try:
            return attempt()
        except Exception as exc:
            if not _is_transport_error(exc):
                raise
            print(f"db: {what} hit a transport error ({exc}); retry {i} of "
                  f"{len(_CONNECT_BACKOFF)} in {delay}s", file=sys.stderr)
            time.sleep(delay)
    return attempt()


# --- remote (libSQL) row wrapper --------------------------------------------
# libsql 0.1.x rows are tuples and Connection has no row_factory; these thin
# wrappers map each tuple to a _Row via cursor.description so every existing
# `row["col"]` site keeps working, and proxy lastrowid / rowcount unchanged.


class _Row:
    """Mirrors sqlite3.Row: name access (row["col"]) AND positional / iteration
    by value (row[0], `(x,) = row`). A plain dict is NOT a faithful stand-in --
    unpacking a dict yields its KEYS, which would silently turn news.py:165's
    `for (seen,) in ...` fuzzy-dedup loop into a compare against column names on
    the remote backend. sqlite3.Row unpacks by value, so this matches it."""

    __slots__ = ("_cols", "_vals")

    def __init__(self, cols, vals):
        self._cols = cols
        self._vals = tuple(vals)

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._vals[self._cols.index(key)]
        return self._vals[key]  # int / slice -> positional, like sqlite3.Row

    def __iter__(self):
        return iter(self._vals)  # by value, so `(seen,) = row` yields the value

    def __len__(self):
        return len(self._vals)

    def keys(self):
        return list(self._cols)


class _Cur:
    def __init__(self, cur):
        self._cur = cur

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    def _wrap(self, tup):
        if tup is None:
            return None
        cols = [d[0] for d in self._cur.description]
        return _Row(cols, tup)

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap(t) for t in self._cur.fetchall()]

    def __iter__(self):
        # libsql 0.1.x Cursor is NOT iterable (unlike sqlite3.Cursor), so we
        # cannot delegate to `for t in self._cur`. Drain via fetchone() -- which
        # both backends support -- and _wrap each row exactly as fetchall does.
        while True:
            tup = self._cur.fetchone()
            if tup is None:
                return
            yield self._wrap(tup)


# --- the reopen guard: which statements can write ---------------------------
# A read leaves nothing uncommitted, so it doesn't shut the reopen guard (Corey,
# 2026-12-20). Before the ruling every statement that ran set _Conn._pending, and one
# that raised left it as it was, so a caller that reads and never commits -- the
# export, collect_verdict, coverage_audit -- shut the guard at its first SELECT:
# 50448413925's export died on a Turso drop at build_state_bills with no reopen. A
# statement the code can't place as a read counts as a write, so the read set is the
# narrowest one that covers the code's SELECT reads: a statement whose first word is
# SELECT. WITH, PRAGMA, EXPLAIN, VALUES, BEGIN and a statement opening on a comment all
# count as writes. By an inventory of the code's execute calls on 4e4bd49, no read
# opens on WITH or a comment, and its three PRAGMA reads (the one-time
# rekey_slug_cases' two and _apply_migrations' table_info) count as writes.
_READ_STATEMENT = re.compile(r"\s*SELECT\b", re.IGNORECASE)


def _can_write(sql) -> bool:
    """Can this statement write? False only for a statement whose first word, after
    leading whitespace, is SELECT in any case; True for everything else."""
    return not (isinstance(sql, str) and _READ_STATEMENT.match(sql))


class _Conn:
    def __init__(self, raw, reopen=None, fk_enforced=True, url=None, token=None):
        self._raw = raw
        # The database URL and token `batch` posts its pipeline with; None on a connection
        # a test wraps directly, which takes the sequential path.
        self.url = url
        self._token = token
        self._http = None
        # False ONLY on a connection whose server refused `PRAGMA foreign_keys = ON`
        # because the token is read-only. Reads are unaffected; the write helpers
        # refuse on it. Defaults True so every existing construction site keeps the
        # contract it already had -- local SQLite, which applies the PRAGMA, and the
        # tests that wrap a raw connection directly.
        self.fk_enforced = fk_enforced
        # `reopen` rebuilds the underlying libSQL connection (same url/token, with
        # PRAGMA foreign_keys re-applied); None on local SQLite and in tests that
        # wrap a connection directly, which disables the reopen-and-retry path.
        self._reopen = reopen
        # Has a statement that can write run since the last commit/rollback? A reopen
        # abandons the open transaction and the failing statement's uncommitted siblings
        # with it, so the retry needs nothing pending. A read never sets it (_can_write):
        # it leaves nothing uncommitted.
        self._pending = False

    def _run(self, sql, params):
        return self._raw.execute(sql, params) if params is not None else self._raw.execute(sql)

    def execute(self, sql, params=None):
        # The guard as it stood before this statement, which the retry below reads. A
        # write turns it on here, before it runs, so a write that raises still holds
        # it over the transaction the driver opened for it, and a retried write keeps
        # it. A read leaves it as it was (Corey, 2026-12-20).
        was = self._pending
        if _can_write(sql):
            self._pending = True
        try:
            cur = self._run(sql, params)
        except Exception as exc:
            # Two failures on an ESTABLISHED connection are retried, each ONCE, and only
            # when nothing is uncommitted -- reopening loses the open transaction, so
            # retrying a statement with uncommitted siblings would silently drop them:
            #   * a STALE STREAM. Turso drops a server-side Hrana stream when a connection
            #     outlives it (a long run: litigation's throttled CourtListener retries
            #     hold one connection ~70min), and the next statement raises
            #       ValueError: Hrana: ... "stream not found: ..."
            #     which stdlib sqlite3 never exposes;
            #   * a TRANSPORT ERROR mid-statement (Corey, 2026-10-05). The 2026-10-04 06:17Z
            #     slot's run died on
            #       ValueError: Hrana: `http error: `connection closed before message completed``
            #     at a new case's first read, with nothing uncommitted, and took executive,
            #     news and state with it. It is said on stderr, so a survived drop shows.
            # The reopen itself climbs the establishment ladder (connect() hands it over).
            # A write pending before this statement re-raises; the next cron run redoes
            # the batch idempotently (INSERT OR IGNORE / content_hash). A failure of the
            # retry raises as it comes.
            # commit() is never retried: it would commit an empty transaction on the fresh
            # connection.
            if self._reopen is None or was:
                raise
            stale = "stream not found" in str(exc).lower()
            if not stale and not _is_transport_error(exc):
                raise
            if not stale:
                print(f"db: a statement hit a transport error with nothing uncommitted ({exc}); "
                      "reopening the connection and retrying it once", file=sys.stderr)
            self._raw = self._reopen()
            cur = self._run(sql, params)
        return _Cur(cur)

    def executescript(self, script):
        # A script is statements the code doesn't place, so it counts as a write and
        # turns the guard on before it runs (Corey, 2026-12-20).
        self._pending = True
        return self._raw.executescript(script)

    def commit(self):
        result = self._raw.commit()
        self._pending = False
        return result

    def rollback(self):
        result = self._raw.rollback()
        self._pending = False
        return result

    def reset(self):
        """Discard the open transaction and rebuild the connection. The caller is
        stating that losing the pending batch is acceptable -- news.py's per-source
        handler, where the batch is one source's uncommitted entries and re-running
        the source re-derives them. Never call this to paper over a mid-batch failure
        whose writes matter; that's what the _pending re-raise in execute() is for.

        This is NOT rollback(): the stream is often already dead when we recover, so
        self._raw.rollback() may itself raise. reset() skips the dead connection and
        builds a fresh one instead. On local SQLite (_reopen is None) there is no
        connection to rebuild, so it just clears _pending and no-ops."""
        if self._reopen is None:
            self._pending = False
            return
        self._raw = self._reopen()
        self._pending = False

    def close(self):
        return self._raw.close()


def recover(conn) -> None:
    """Discard an aborted transaction so a per-item handler can carry on. On the
    remote _Conn the Hrana stream may already be dead, so reset() abandons it and
    rebuilds the connection; local SQLite (and tests that wrap a raw sqlite3
    connection directly) has no reset(), where a plain rollback() is enough. The
    getattr, rather than a type check, is what lets those raw-connection tests take
    the rollback path.

    This helper exists because a handler that calls rollback() on a dead stream
    raises inside the handler and takes down the very run the handler was written
    to keep alive -- the failure family in legislation.py that handoff 15 closed."""
    reset = getattr(conn, "reset", None)
    if reset is not None:
        reset()
    else:
        conn.rollback()


# A remote database URL starts with one of these. A libsql connection to a `file:`
# URL is local, yet it is still a `_Conn`, so `backend()` cannot tell the two apart;
# only the URL can.
REMOTE_URL_SCHEMES = ("libsql://", "https://", "wss://")

# THE CI FLAG (R1, Corey, 2026-09-28). `collect.yml` sets it for the whole job. With it
# set, the local fallback is refused at the first database call any step makes -- every
# collector's init_db(), the export, the heartbeat -- so a run whose URL secret is empty
# or local fails before any channel runs, commits nothing and spends nothing. Without
# the guard such a run went GREEN: six channels against a throwaway file, snapshots built
# from it committed over the real ones, and on the state slot real LegiScan queries that
# the Turso ledger never saw. The check reads the environment and makes NO network call:
# a preflight step that connected would be the unguarded connection collect.yml records
# losing three cycles to a Turso 502 on 08-06/07.
REQUIRE_REMOTE_ENV = "PSEPHOS_REQUIRE_REMOTE"


def require_remote_url(what: str = "this run") -> None:
    """Raise unless TURSO_DATABASE_URL names a remote database. The companion of
    `require_remote(conn)` for the moment before any connection exists. The message
    names the variable and never its value."""
    url = (os.environ.get("TURSO_DATABASE_URL") or "").strip()
    if not url:
        fault = "TURSO_DATABASE_URL is empty or unset"
    elif not url.lower().startswith(REMOTE_URL_SCHEMES):
        fault = ("TURSO_DATABASE_URL is not a remote URL (it must start with "
                 + ", ".join(REMOTE_URL_SCHEMES) + ")")
    else:
        return
    raise RuntimeError(
        f"{what} requires the remote Turso database, but {fault}. Refusing the local "
        f"SQLite fallback before any channel runs: nothing is fetched, written or "
        f"committed. Check the TURSO_DATABASE_URL Actions secret."
    )


def _remote_url(path: str | None) -> str | None:
    """The Turso URL to use, or None to use local SQLite. An explicit path always
    means local (tests/dev); otherwise honor TURSO_DATABASE_URL if present. Under the
    CI flag an absent or local URL raises instead of falling back."""
    if path is not None:
        return None
    if os.environ.get(REQUIRE_REMOTE_ENV) == "1":
        require_remote_url(f"this run ({REQUIRE_REMOTE_ENV}=1)")
    return os.environ.get("TURSO_DATABASE_URL") or None


def _remote_token() -> str:
    token = os.environ.get("TURSO_AUTH_TOKEN")
    if not token:
        raise RuntimeError(
            "TURSO_DATABASE_URL is set but TURSO_AUTH_TOKEN is missing. "
            "Set it in .env (local) or as a GitHub Actions secret."
        )
    return token


# Guarded column-adds for tables that predate a column. SQLite has no
# `ADD COLUMN IF NOT EXISTS`, and init_db's schema only CREATEs (never
# ALTERs), so a live table that already exists -- the remote Turso `items`, or a
# seeded local db -- never gains a new column from the schema text alone. Each
# entry is (table, column, decl). The column must be nullable with an implicit
# NULL default for SQLite to accept ADD COLUMN carrying a REFERENCES clause.
_MIGRATIONS = [
    ("items", "state_bill_id", "TEXT REFERENCES state_bills(state_bill_id)"),
    ("cases", "entries_synced_at", "TEXT"),
    ("cases", "superseded_by", "TEXT REFERENCES cases(case_id)"),
    ("cases", "status_checked_at", "TEXT"),
    ("cases", "state", "TEXT"),
    ("items", "outlet", "TEXT"),
    ("cases", "date_terminated", "TEXT"),
    # legiscan_usage predates the cache-hit proxy (handoff 98b §4d); the live Turso
    # table was created 2026-09-24 with only month/queries/updated_at.
    ("legiscan_usage", "masterlists", "INTEGER NOT NULL DEFAULT 0"),
    ("legiscan_usage", "unchanged_masterlists", "INTEGER NOT NULL DEFAULT 0"),
    # R1 (Corey, 2026-09-30): the CourtListener entry id on rows and items, and when a
    # row's text was first held. schema.sql indexes both cl_entry_id columns, so these
    # land before its statements run, as items.state_bill_id did.
    ("case_entries", "cl_entry_id", "INTEGER"),
    ("case_entries", "seen_at", "TEXT"),
    ("case_entries", "seen_by", "TEXT"),
    ("items", "cl_entry_id", "INTEGER"),
    # R1 step d's fold (collectors/cl_fold.py): no reader before the switch selects these.
    ("items", "merged_into", "INTEGER"),
    ("items", "display_title", "TEXT"),
    ("items", "display_summary", "TEXT"),
    ("items", "display_at", "TEXT"),
    ("items", "updated_at", "TEXT"),
    # Display captions (2026-10-05): the page's caption where a config seed sets one.
    ("cases", "display_caption", "TEXT"),
]


def _apply_migrations(conn) -> None:
    """Bridge a live table to a newly-added column, and run BEFORE the schema's
    statements. The schema indexes items(state_bill_id); that CREATE INDEX
    would fail on a legacy `items` whose column isn't there yet, so the ALTER has
    to land first. On a FRESH db the table doesn't exist here -- we skip, and the
    CREATE (run next with the schema) adds the column and its index directly. On
    re-run the column is already present, so this no-ops. foreign_keys is off
    during init, so ALTER ... REFERENCES a not-yet-created parent is accepted.
    PRAGMA table_info yields the column name at index 1 on both backends (raw
    libSQL remote, stdlib sqlite3 local), so positional access works for both."""
    for table, column, decl in _MIGRATIONS:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            continue  # fresh db: the schema's CREATE adds the column + index
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _schema_for_remote(schema: str) -> str:
    """Schema text minus PRAGMA lines: journal_mode=WAL is a local-file concept
    (server-managed on Turso) and foreign_keys is set per-connection at connect. For tests
    that run the schema on a libsql connection (tests/test_litigation.py). init_db's Turso
    branch leaves the PRAGMAs out piece by piece instead (_is_pragma), so a refused
    statement's place counts them as the file does."""
    lines = Path(schema).read_text(encoding="utf-8").splitlines()
    kept = [ln for ln in lines if not ln.strip().upper().startswith("PRAGMA")]
    return "\n".join(kept)


class SchemaError(RuntimeError):
    """init_db's Turso branch could not apply the schema: a statement the database refused,
    named by its place in the file and its first line, which rolls the whole file back; the
    batch itself failing; or schema text that does not split into whole statements."""


# A line comment or a block comment, for telling a statement from a run of comments.
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?(?:\*/|\Z)", re.S)


def _sql_body(text: str) -> str:
    """`text` without its comments and surrounding whitespace. Quotes aren't read, so a
    comment marker inside one cuts text that is really there; the quote's own opening
    character survives the cut, so a statement never reads as empty this way."""
    return _SQL_COMMENT.sub("", text).strip()


def _statement_head(stmt: str) -> str:
    """A statement's first line after the comments that lead it, cut to 120 characters."""
    text = stmt.lstrip()
    while text.startswith(("--", "/*")):
        end = text.find("\n") if text.startswith("--") else text.find("*/")
        text = "" if end < 0 else text[end + (1 if text.startswith("--") else 2):].lstrip()
    line = (text.splitlines() or [""])[0].strip()
    return line if len(line) <= 120 else line[:117] + "..."


def _schema_statements(script: str) -> list[str]:
    """`script` as its statements, in order, each one whole with its semicolon (Corey,
    2026-12-20). A statement ends at the first semicolon after which
    sqlite3.complete_statement reads the text as complete, so a semicolon inside a quote,
    a comment or a trigger's BEGIN ... END stays in its statement. Each piece must hold
    exactly one: it is one step of the batch, named by its place when it fails, and on a
    local file libsql's execute() runs the first statement of a string that holds two and
    drops the second without an error. A piece of comments alone, or a stray
    semicolon, is dropped. Text after the last semicolon that is more than comments raises,
    since it is a statement cut short."""
    out: list[str] = []
    start = 0
    for i, ch in enumerate(script):
        if ch == ";" and sqlite3.complete_statement(script[start:i + 1]):
            piece = script[start:i + 1].strip()
            if _sql_body(piece) != ";":
                out.append(piece)
            start = i + 1
    if _sql_body(script[start:]):
        raise SchemaError("schema: text after the last statement ends with no semicolon: "
                          f"{_statement_head(script[start:])}")
    return out


def _is_pragma(piece: str) -> bool:
    """Is this piece a PRAGMA? journal_mode=WAL is a local-file concept (server-managed on
    Turso) and foreign_keys is set per connection, and the batch sets it as its first step."""
    return _sql_body(piece).upper().startswith("PRAGMA")


def _apply_schema(conn, script: str) -> None:
    """Send `script`'s statements, its PRAGMAs left out, to Turso as one `batch`
    transaction (Corey, 2026-12-20, amending the morning's ruling of one statement at a
    time). `script` is the file's own text, so a statement's place counts the PRAGMAs too,
    and a reader counting statements in schema.sql lands on the one named. libsql's
    executescript sent the file as one pipeline request too, and dropped a failing step's
    error and the steps after it, so a statement Turso refused left init_db returning and
    the run green (found 2026-12-18). The batch reads each step's error. A statement the database refuses rolls
    the whole file back and raises SchemaError naming it by its place and first line,
    scrubbed, which ends the collector and turns the run red; the schema stands as it was.
    A transport error goes up as itself, never retried here, for _retry_transport to re-run
    the whole bootstrap. The tables and indexes are IF NOT EXISTS, and both views are
    dropped and made again inside the transaction, so a reader meets each view as it was or
    as it is, never absent, and two init_db runs can't interleave on a CREATE VIEW. The
    batch opens with BEGIN IMMEDIATE: its first statements are IF NOT EXISTS no-ops that
    only read, and a deferred BEGIN upgraded to a write at the first DROP VIEW meets another
    connection's write at once as "database is locked", with no wait (the review of this
    build, 2026-12-20). IMMEDIATE takes the write lock at the BEGIN, where the busy wait
    applies, as it did for each statement under executescript. On a `file:` URL (the tests)
    the batch runs locally, as one transaction too."""
    pieces = _schema_statements(script)
    sent = [(n, piece) for n, piece in enumerate(pieces, start=1) if not _is_pragma(piece)]
    try:
        batch(conn, [(piece, ()) for _, piece in sent], retry=False, immediate=True)
    except Exception as exc:
        if _is_transport_error(exc):
            raise
        step = getattr(exc, "batch_step", None)
        if step is None:
            raise SchemaError(f"schema.sql's batch of {len(sent)} statements failed: "
                              f"{_scrubbed(exc)}") from None
        place, piece = sent[step - 1]
        reason = getattr(exc, "reason", None)
        detail = (common.escape_controls(scrub.scrub_body(reason)[:300]) if reason
                  else _scrubbed(exc))
        raise SchemaError(f"schema.sql statement {place} of {len(pieces)} failed "
                          f"({_statement_head(piece)}), and the file rolled back: "
                          f"{detail}") from None


def connect(path: str | None = None):
    """Open a connection. Rows support name access (`row["col"]`) on both backends
    and foreign keys are enforced per-connection."""
    url = _remote_url(path)
    if url:
        token = _remote_token()

        def _open():
            """Open a raw connection. Returns (raw, fk_enforced)."""
            raw = libsql.connect(database=url, auth_token=token)
            try:
                # libsql.connect() is lazy, so this PRAGMA is the first round trip
                # and therefore where establishment actually fails. It is also the
                # setting every remote connection needs, so the probe is free.
                raw.execute("PRAGMA foreign_keys = ON")
                return raw, True
            except Exception as exc:
                if not _is_write_forbidden(exc):
                    _close_quietly(raw)
                    raise
            # A READ-ONLY TOKEN REFUSED THE PRAGMA. That refusal is the token working
            # as mapped, not a fault -- but Turso counts this PRAGMA as a WRITE, and
            # it sits on the connect path, so the refusal made every read-only
            # connection impossible rather than merely unable to write. audit.yml ran
            # for the first time on 2026-09-08 and died here, before reading a row.
            #
            # Proceeding is correct rather than a concession: foreign keys constrain
            # WRITES, and a session that cannot write needs no enforcement. What does
            # need replacing is the probe -- the PRAGMA was also how establishment
            # was proven, so SELECT 1 takes that job. A transport failure on it still
            # reaches _retry_transport, unchanged.
            #
            # The connection is marked fk_enforced=False and the write helpers refuse
            # on it. The server would refuse them anyway; the flag is what stops a
            # future writer INHERITING this fallback silently.
            try:
                raw.execute("SELECT 1")
            except Exception:
                _close_quietly(raw)
                raise
            return raw, False

        def _open_retrying():
            return _retry_transport(_open, "connect")

        # `reopen` gets the retrying variant, so _Conn.execute's stale-stream
        # recovery and reset() inherit the ladder: they rebuild through this exact
        # path, and a rebuild landing inside a blip would otherwise fail outright --
        # the wider blast radius of the two call sites, since it fires mid-run.
        # `reopen` drops the flag deliberately: a rebuild goes through the same
        # url and token and therefore reaches the same permission, so a connection
        # cannot change its fk_enforced under itself mid-run.
        raw, fk_enforced = _open_retrying()
        return _Conn(raw, reopen=lambda: _open_retrying()[0], fk_enforced=fk_enforced,
                     url=url, token=token)
    conn = sqlite3.connect(path if path is not None else DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # SAY SO WHEN THE FALLBACK IS TAKEN BY ACCIDENT. An explicit path means local was
    # ASKED for (tests, offline dev) and is silent. No path and no URL means the
    # caller wanted whatever `connect()` gives and got the local file -- which is
    # the trap: a `.env` sitting on disk is not the environment, and a script that
    # forgets `config.load_env()` reads a stale local database while looking exactly
    # like a production read. Measured 2026-08-15: an ad-hoc query reported 12 news
    # items against production's 87, and what exposed it was an unrelated missing
    # table raising sqlite3.OperationalError -- an accident of which query ran
    # first. A single-query session has no such accident available.
    if path is None:
        print(f"db: no TURSO_DATABASE_URL in the environment; using the local SQLite "
              f"fallback at {DB_PATH}. Numbers read here are NOT production. Call "
              "config.load_env() first if you meant Turso.", file=sys.stderr)
    return conn


def backend(conn) -> str:
    """Name the backend a connection actually reached: `turso` or `sqlite`.

    THE DISCRIMINATOR IS THE CONNECTION OBJECT, NOT THE ENVIRONMENT, and that is the
    whole point. Every other way of asking -- is `.env` present, is TURSO_DATABASE_URL
    set now, did I mean to load it -- describes intent, and intent is what goes wrong.
    The object records what happened.

    Use it in any read-only analysis that reports a figure, so the figure arrives with
    its provenance attached. `tools/coverage_audit.py` is unaffected by the trap
    because it calls `config.load_env()` itself before connecting; that is the pattern
    to copy, not a reason to skip naming the backend."""
    return "turso" if isinstance(conn, _Conn) else "sqlite"


def require_remote(conn, what: str = "this reading") -> None:
    """Raise unless `conn` reached Turso. For scripts and analyses whose output is
    only meaningful against production -- an alarm, an audit, a count quoted into a
    doc. Fails loudly and immediately rather than answering from the local fallback,
    which is the failure mode this exists to remove: a wrong number that looks right."""
    if backend(conn) != "turso":
        raise RuntimeError(
            f"{what} requires the remote Turso database, but this connection is "
            f"local SQLite. Call config.load_env() before db.connect(), and check "
            f"TURSO_DATABASE_URL is in the .env being loaded."
        )


def init_db(path: str | None = None, schema: str = SCHEMA_PATH) -> None:
    """Apply the schema. Idempotent. Remote: the migrations over libSQL and committed, then
    the file, its PRAGMAs left out, as one batch transaction that raises on a refused
    statement and applies nothing (_apply_schema). Local: create the data dir and run the
    full script, whose executescript raises on a failed statement in the standard library."""
    url = _remote_url(path)
    if url:
        def _bootstrap():
            token = _remote_token()
            raw = libsql.connect(database=url, auth_token=token)
            conn = _Conn(raw, url=url, token=token)
            try:
                _apply_migrations(raw)
                # The ALTERs commit before the batch, which runs on its own stream and takes
                # the write lock at its BEGIN IMMEDIATE: a write left open here would hold it.
                raw.commit()
                _apply_schema(conn, Path(schema).read_text(encoding="utf-8"))
            finally:
                # _close_quietly, not close(): on the failure path this connection
                # is the dead one, and a raising close() would replace the transport
                # error _retry_transport branches on with an unrelated one.
                if conn._http is not None:
                    _close_quietly(conn._http)
                _close_quietly(raw)

        # The whole bootstrap retries, not just libsql.connect(): the observed 502s
        # were raised by _apply_migrations' first statement, so retrying the connect
        # alone would have retried nothing. Re-running it is safe -- the ALTERs are
        # existence-guarded, and the schema's batch commits whole or not at all, its
        # tables and indexes CREATE ... IF NOT EXISTS and its views dropped and made again.
        _retry_transport(_bootstrap, "schema bootstrap")
        return
    target = path if path is not None else DB_PATH
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    sql = Path(schema).read_text(encoding="utf-8")
    conn = sqlite3.connect(target)
    try:
        _apply_migrations(conn)
        conn.executescript(sql)
        conn.commit()
    finally:
        conn.close()


def _require_writable(conn, what: str) -> None:
    """Refuse a write on a connection opened with a read-only token.

    THE SERVER IS THE REAL ENFORCEMENT and this does not pretend otherwise -- a write
    that got past here would still come back BLOCKED. What this adds is WHERE the
    refusal happens and what it says. Without it the failure arrives from three
    layers down as a Hrana stream error naming a PRAGMA the caller never wrote,
    which is how the read-only path was misread as a connection fault in the first
    place (2026-09-08, audit.yml's first run).

    It reads `fk_enforced` rather than a separate read-only flag on purpose: those
    are the same fact. The connection is unenforced BECAUSE the session cannot
    write, and keeping one attribute keeps them from drifting apart.

    getattr with a True default so a local sqlite3.Connection -- which has no such
    attribute and enforces the PRAGMA successfully -- passes untouched."""
    if getattr(conn, "fk_enforced", True):
        return
    raise RuntimeError(
        f"{what} refused: this connection was opened with a READ-ONLY Turso token. "
        f"Its server declined `PRAGMA foreign_keys = ON`, so foreign keys are not "
        f"enforced on it and no write may run through it. Reads are unaffected. "
        f"Anything that mutates needs a writing token in TURSO_AUTH_TOKEN -- see "
        f"the read-only branch in db.connect()."
    )


def upsert_sql(table: str, row: dict, pk: str) -> tuple[str, list]:
    """`upsert`'s statement and its parameters, for `batch`."""
    cols = list(row)
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != pk)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT({pk}) DO UPDATE SET {updates}"
    )
    return sql, [row[c] for c in cols]


def upsert(conn, table: str, row: dict, pk: str) -> None:
    """INSERT, or UPDATE the non-pk columns on conflict with the primary key."""
    _require_writable(conn, f"upsert into {table}")
    conn.execute(*upsert_sql(table, row, pk))


def increment(conn, table: str, pk: str, key, counters: dict, row: dict) -> None:
    """INSERT a counter row, or ADD each of `counters` ({column: by}) to it on
    conflict with `pk`.

    Not `upsert`: upsert REPLACES on conflict, and a counter with more than one
    writer (the cron and a local tool both spending one LegiScan allowance) has to
    accumulate or the second writer erases the first. The sum happens in SQL, so
    there is no read-modify-write window between writers. `row` carries the other
    columns, which are replaced on conflict as upsert would; no counter column may
    be in it."""
    _require_writable(conn, f"increment on {table}")
    cols = [pk, *counters, *row]
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join([*(f"{c} = {table}.{c} + excluded.{c}" for c in counters),
                         *(f"{c} = excluded.{c}" for c in row)])
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT({pk}) DO UPDATE SET {updates}"
    )
    conn.execute(sql, [key, *counters.values(), *row.values()])


def insert_ignore_sql(table: str, row: dict, after_change: bool = False) -> tuple[str, list]:
    """`insert_ignore`'s statement and its parameters, for `batch`. With `after_change` the
    row goes in only when the statement before it on the connection changed a row (SQLite's
    `changes()`): inside a batch, which cannot branch between round trips, this stands in
    for `if insert_ignore(...)` on the statement before."""
    cols = list(row)
    placeholders = ", ".join("?" for _ in cols)
    head = f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) "
    tail = (f"SELECT {placeholders} WHERE changes() > 0" if after_change
            else f"VALUES ({placeholders})")
    return head + tail, [row[c] for c in cols]


def insert_ignore(conn, table: str, row: dict) -> bool:
    """INSERT OR IGNORE; return True if a new row was added.

    Relies on the table's UNIQUE constraints and unique indexes to drop duplicates,
    which is how bill_actions, bill_relations, and items stay idempotent across runs.
    bill_actions' undated rows conflict on `uq_bill_actions_undated` (schema.sql).
    """
    _require_writable(conn, f"insert into {table}")
    cur = conn.execute(*insert_ignore_sql(table, row))
    return cur.rowcount > 0


# --- a batch: many statements, one round trip (Corey, 2026-12-13) -------------
# libsql sends each statement as its own Hrana request to the database's /v2/pipeline
# endpoint, so a write's length is its statement count times the runner's round trip to
# Turso (aws-us-west-2). S. 1383's write is 438 statements: 1.70s from a us-west-2 runner
# and 68.62s from eastus2 (run 48987971127), as docs/status.md reads them. `batch` posts a
# list of statements as ONE pipeline request on a fresh stream: PRAGMA foreign_keys, BEGIN,
# each statement on the condition that the step before it succeeded, COMMIT on the same
# condition, and a ROLLBACK that runs when the COMMIT did not. The batch commits whole or
# not at all, and the stream closes with the request.
#
# A transport error (a dropped connection, a timeout, a 502, 503 or 504 from Turso's edge)
# retries the whole batch once, on a fresh HTTP connection, and says so on stderr. Nothing
# in a failed batch has committed when its reply says so; a dropped reply can also follow a
# COMMIT the server ran, and the retry is safe there too, because every statement a caller
# batches must be idempotent (an upsert, an INSERT OR IGNORE): it writes the same values
# again, each INSERT OR IGNORE counting zero and each upsert its row. A statement the server
# refuses is not retried; the error names it.
#
# No requests or urllib3 exception leaves this code, as a message or on an exception chain:
# urllib3 names the host in every connect failure and timeout (`HTTPSConnectionPool(host=...)`),
# and Actions masks the secret `libsql://host`, never the bare host. Each is scrubbed where it
# is caught and raised again `from None` (the review of this unit, 2026-12-13, found the
# chain printing the host eight times when the retry and recover's reopen both failed).

PIPELINE_TIMEOUT_S = 120.0
_PIPELINE_TRANSPORT_STATUS = (502, 503, 504)
_PIPELINE_TRANSPORT_ERRORS = (requests.ConnectionError, requests.Timeout,
                              requests.exceptions.ChunkedEncodingError)


class BatchError(RuntimeError):
    """A batch the server refused or did not commit. Nothing in it was written. `reason` is
    the server's message and code for the step it refused, a PRAGMA, BEGIN or COMMIT among
    them, and `batch_step` the refused statement's place in the batch, counted from 1, None
    when the refused step is no statement of the caller's. Both are None when no step was
    refused: a request the pipeline refused whole, an HTTP status, a reply that isn't JSON."""

    def __init__(self, message: str, batch_step: int | None = None, reason: str | None = None):
        super().__init__(message)
        self.batch_step = batch_step
        self.reason = reason


class _PipelineTransport(Exception):
    """A pipeline request that met a transport failure: the one class `batch` retries."""


def _pipeline_url(url: str) -> str:
    """The database's Hrana pipeline endpoint: libsql://host, wss://host and https://host
    all answer HTTP at https://host/v2/pipeline."""
    host = url.split("://", 1)[-1].split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return f"https://{host}/v2/pipeline"


def _hrana_value(v) -> dict:
    """One statement parameter as a Hrana value. Every type a caller passes is named here,
    and any other raises rather than reaching the server as text."""
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    if isinstance(v, str):
        return {"type": "text", "value": v}
    raise TypeError(f"batch: no Hrana value for a {type(v).__name__} parameter")


def pipeline_body(statements, immediate: bool = False) -> dict:
    """The one pipeline request a batch sends: the steps, then the stream's close."""
    steps = [{"stmt": {"sql": "PRAGMA foreign_keys = ON"}},
             {"stmt": {"sql": _begin(immediate)}, "condition": {"type": "ok", "step": 0}}]
    for sql, params in statements:
        steps.append({"stmt": {"sql": sql, "args": [_hrana_value(p) for p in params]},
                      "condition": {"type": "ok", "step": len(steps) - 1}})
    commit = len(steps)
    steps.append({"stmt": {"sql": "COMMIT"}, "condition": {"type": "ok", "step": commit - 1}})
    steps.append({"stmt": {"sql": "ROLLBACK"},
                  "condition": {"type": "not", "cond": {"type": "ok", "step": commit}}})
    return {"requests": [{"type": "batch", "batch": {"steps": steps}}, {"type": "close"}]}


def _statement_name(sql: str) -> str:
    """A statement's verb and table, for an error line: `INSERT OR IGNORE INTO items`."""
    words = sql.split()
    if "INTO" in words:
        return " ".join(words[: words.index("INTO") + 2])
    return " ".join(words[:2])


def batch_counts(reply: dict, statements) -> list[int]:
    """The rows each statement changed, from the pipeline's reply. Raises BatchError when
    the batch did not commit, naming the first step the server refused."""
    results = reply.get("results") or []
    first = results[0] if results else {}
    if first.get("type") != "ok":
        err = first.get("error") or {}
        raise BatchError("batch: the pipeline refused the batch: " + common.escape_controls(
            f"{err.get('message')} (code {err.get('code')})"))
    result = first["response"]["result"]
    step_results, step_errors = result["step_results"], result["step_errors"]
    n = len(statements)
    commit = n + 2
    for i, err in enumerate(step_errors[:commit + 1]):
        if not err:
            continue
        step = None
        if i == 0:
            what = "PRAGMA foreign_keys = ON"
        elif i == 1:
            what = "BEGIN"
        elif i == commit:
            what = "COMMIT"
        else:
            step = i - 1
            what = f"statement {step} of {n} ({_statement_name(statements[i - 2][0])})"
        reason = f"{err.get('message')} (code {err.get('code')})"
        raise BatchError(f"batch: {what} failed, nothing written: "
                         f"{common.escape_controls(reason)}", batch_step=step, reason=reason)
    if step_results[commit] is None:
        raise BatchError("batch: the COMMIT did not run and no step names an error")
    return [int(r["affected_row_count"]) for r in step_results[2:commit]]


def _scrubbed(exc: BaseException) -> str:
    """An exception's type and text with every credential and the Turso host replaced, on
    one line (common.escape_controls, Corey 2026-12-21)."""
    return common.escape_controls(scrub.scrub_body(f"{type(exc).__name__}: {exc}"))


def _post_pipeline(conn, body: dict) -> dict:
    """One POST of the pipeline on the connection's HTTP session."""
    if conn._http is None:
        conn._http = requests.Session()
    try:
        resp = conn._http.post(_pipeline_url(conn.url), json=body, timeout=PIPELINE_TIMEOUT_S,
                               headers={"Authorization": f"Bearer {conn._token}"})
    except _PIPELINE_TRANSPORT_ERRORS as exc:
        raise _PipelineTransport(_scrubbed(exc)) from None
    except requests.RequestException as exc:
        raise BatchError(f"batch: the pipeline request failed: {_scrubbed(exc)}") from None
    if resp.status_code in _PIPELINE_TRANSPORT_STATUS:
        raise _PipelineTransport(f"HTTP {resp.status_code}")
    if resp.status_code != 200:
        # Scrubbed whole, then cut: a cut first can leave a host's prefix the replace misses.
        raise BatchError(f"batch: the pipeline answered HTTP {resp.status_code}: "
                         f"{common.escape_controls(scrub.scrub_body(resp.text)[:300])}")
    try:
        return resp.json()
    except ValueError:
        raise BatchError("batch: the pipeline's HTTP 200 reply is not JSON") from None


def _begin(immediate: bool) -> str:
    return "BEGIN IMMEDIATE" if immediate else "BEGIN"


def _batch_remote(conn, statements, retry: bool = True, immediate: bool = False) -> list[int]:
    body = pipeline_body(statements, immediate)
    try:
        return batch_counts(_post_pipeline(conn, body), statements)
    except _PipelineTransport as exc:
        if not retry:
            raise
        first = str(exc)
    # The retry runs outside the except, so nothing raised from here on, a cancellation in
    # the sleep included, carries the first failure on its chain.
    print(f"db: a batch of {len(statements)} statements hit a transport error ({first}); "
          "retrying it once on a fresh connection", file=sys.stderr)
    _close_quietly(conn._http)
    conn._http = None
    time.sleep(_CONNECT_BACKOFF[0])
    try:
        reply = _post_pipeline(conn, body)
    except _PipelineTransport as again:
        raise BatchError(f"batch: the retry hit a transport error too: {again}") from None
    return batch_counts(reply, statements)


def _batch_local(conn, statements, immediate: bool = False) -> list[int]:
    """The same batch on a connection with no pipeline (local SQLite, a test's wrapped
    connection, libsql on a `file:` URL): BEGIN, each statement in order, then one commit;
    any failure rolls all of it back and raises as it came, carrying the failed statement's
    place as `batch_step`. The BEGIN is explicit because neither driver opens a transaction
    before DDL on its own, and init_db's schema batch is DDL (_apply_schema)."""
    counts = []
    try:
        conn.execute(_begin(immediate))
        for n, (sql, params) in enumerate(statements, start=1):
            try:
                counts.append(conn.execute(sql, params).rowcount)
            except Exception as exc:
                exc.batch_step = n
                raise
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            recover(conn)
        raise
    return counts


def batch(conn, statements, retry: bool = True, immediate: bool = False) -> list[int]:
    """Run `statements`, a list of (sql, params), as one transaction, and return the rows
    each changed. On Turso it is one pipeline request, one round trip; elsewhere it runs
    them in order and commits. Every statement must be idempotent: a transport error retries
    the whole batch once (see above). With `retry` False it goes up at once instead, scrubbed,
    for a caller that runs its own ladder (init_db's schema, _apply_schema). With `immediate`
    the batch opens with BEGIN IMMEDIATE, taking the write lock before its first statement,
    for a batch whose first statements only read (_apply_schema)."""
    _require_writable(conn, "batch")
    pending = conn._pending if isinstance(conn, _Conn) else getattr(conn, "in_transaction", False)
    if pending:
        # On Turso the batch is its own stream: a write left open on this connection holds
        # the lock the batch's first write would wait on. Locally its commit would take
        # those statements with it. Either way the caller commits first.
        raise BatchError("batch: the connection holds uncommitted statements; commit them "
                         "before a batch, which runs as its own transaction")
    statements = list(statements)
    url = getattr(conn, "url", None)
    if url and url.lower().startswith(REMOTE_URL_SCHEMES):
        return _batch_remote(conn, statements, retry, immediate)
    return _batch_local(conn, statements, immediate)


if __name__ == "__main__":
    config.load_env()
    init_db()
    where = "Turso" if os.environ.get("TURSO_DATABASE_URL") else DB_PATH
    print(f"Initialized schema on {where} from {SCHEMA_PATH}")
