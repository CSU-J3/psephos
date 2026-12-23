"""Turso's /v2/pipeline played by SQLite, for the tests that drive `db.batch`'s remote path
(test_db_batch.py) and init_db's schema batch (test_schema_bootstrap.py). Moved here unchanged
from test_db_batch.py on 2026-12-20. Not a test module: pytest collects test_*.py alone.

IT REFUSES A FILE IN WAL MODE WHEN IT CONNECTS (Corey, 2026-12-22). The schema tests open one
file with libsql and with the standard library's sqlite3 in one process: two copies of
SQLite, each keeping its own list of the files it holds open, so a close() in either can clear
the POSIX locks the other holds on the file and its WAL index (HOWTOCORRUPT). ci 51196490102
met it on Linux as a disk I/O error, on both attempts, where the workstation passed the same
test 40 of 40: Windows locks aren't POSIX advisory locks. The refusal holds for every file, and
makes a fixture left in WAL fail on the workstation too. A file the pipeline makes from nothing
is never in WAL, since the batch sends no journal-mode PRAGMA (its one PRAGMA turns foreign
keys on, and schema.sql's are left out), and a fixture another branch built goes to
rollback-journal mode through `rollback_journal`, the one helper for it.
"""
from __future__ import annotations

import json
import sqlite3

HOWTOCORRUPT = "https://www.sqlite.org/howtocorrupt.html, section 2.3"


class WalFileRefused(BaseException):
    """_Hrana met a file in WAL mode. A BaseException, as tests/conftest.py's network guard
    is, so no handler in db.py can fold it into a SchemaError a test's pytest.raises would
    match: it reaches pytest as itself."""


def in_wal_mode(path) -> bool:
    """The database header's file format write version, byte 18, is 2 for WAL and 1 for a
    rollback journal (sqlite.org/fileformat.html, the database header). Read off the file, so
    the check opens no SQLite connection on a WAL file. A missing or empty file is a new one."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
    except FileNotFoundError:
        return False
    return len(head) == 20 and head[18] == 2


def rollback_journal(path) -> None:
    """Put a fixture's SQLite file in rollback-journal mode, the mode of a file the pipeline
    makes from nothing. schema.sql's PRAGMA leaves the local branch's file in WAL."""
    c = sqlite3.connect(path)
    try:
        mode = c.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
    finally:
        c.close()
    assert mode == "delete", f"{path} stayed in {mode} mode"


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
        if in_wal_mode(self.path):
            raise WalFileRefused(
                f"_Hrana refuses {self.path}: the file is in WAL mode, where libsql and the "
                f"standard library's sqlite3 in one process can each clear the POSIX locks the "
                f"other holds with a close() ({HOWTOCORRUPT}). Put the fixture "
                f"in rollback-journal mode with hrana_fake.rollback_journal(path).")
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
