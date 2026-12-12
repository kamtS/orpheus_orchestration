"""SQLite is the authority for claims, project holds and step outcomes."""

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class Queue:
    """Open a short transaction per operation. Separate callers can share one file."""

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.clock = clock
        with self._transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS control (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                active_at REAL, paused INTEGER)""")
            db.execute("INSERT OR IGNORE INTO control VALUES(1, ?, 0)", (clock(),))
            db.execute("CREATE TABLE IF NOT EXISTS holds(project TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY, project TEXT, goal TEXT, priority INTEGER,
                state TEXT DEFAULT 'ready', checkpoint TEXT DEFAULT '',
                note TEXT DEFAULT '', decision TEXT DEFAULT '', claim TEXT, worker TEXT, started REAL,
                steps INTEGER DEFAULT 0, consecutive INTEGER DEFAULT 0)""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_writer
                ON tasks(project) WHERE state='running'""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                at REAL, task INTEGER, state TEXT, note TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS unavailable (
                worker TEXT PRIMARY KEY, until_at REAL)""")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def _log(self, db, task, state, note):
        db.execute(
            "INSERT INTO events VALUES(?,?,?,?)", (self.clock(), task, state, note)
        )

    def add(self, project, goal, priority=0):
        if not project.strip() or not goal.strip():
            raise ValueError("Provide a project and goal")
        with self._transaction() as db:
            task = db.execute(
                "INSERT INTO tasks(project,goal,priority) VALUES(?,?,?)",
                (project.strip(), goal.strip(), priority),
            ).lastrowid
            self._log(db, task, "ready", "Added")
            return task

    def signal(self, action, project=None):
        """Hold blocks new steps immediately. Wait for an existing step to finish."""
        with self._transaction() as db:
            if action in ("hold", "release"):
                if not project or not project.strip():
                    raise ValueError("Project required")
                query = (
                    "INSERT OR IGNORE INTO holds VALUES(?)"
                    if action == "hold"
                    else "DELETE FROM holds WHERE project=?"
                )
                db.execute(query, (project.strip(),))
            elif action in ("pause", "resume"):
                db.execute("UPDATE control SET paused=?", (action == "pause",))
            elif action not in ("active", "away"):
                raise ValueError("Unknown signal")
            db.execute(
                "UPDATE control SET active_at=?",
                (None if action == "away" else self.clock(),),
            )
            self._log(db, None, action, project or "")

    def _mode(self, db):
        last, paused = db.execute("SELECT active_at, paused FROM control").fetchone()
        if paused:
            return "paused", 0
        if last is None or self.clock() - last >= 1800:
            return "away", 4
        return "active", 1

    def status(self):
        with self._transaction() as db:
            mode, limit = self._mode(db)
            return {
                "mode": mode,
                "limit": limit,
                "holds": [
                    r[0]
                    for r in db.execute("SELECT project FROM holds ORDER BY project")
                ],
                "tasks": [
                    dict(r) for r in db.execute("SELECT * FROM tasks ORDER BY id")
                ],
                "cooling_down": [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM unavailable WHERE until_at>?", (self.clock(),)
                    )
                ],
            }

    def history(self):
        with self._transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM events ORDER BY rowid")]

    def claim(self, workers):
        """Reserve one step. The transaction also serialises competing dispatchers."""
        with self._transaction() as db:
            _, limit = self._mode(db)
            busy = [
                r[0]
                for r in db.execute("SELECT worker FROM tasks WHERE state='running'")
            ]
            if len(busy) >= limit:
                return None
            offline = {
                r[0]
                for r in db.execute(
                    "SELECT worker FROM unavailable WHERE until_at>?", (self.clock(),)
                )
            }
            worker = min(
                (w for w in workers if w not in offline), key=busy.count, default=None
            )
            if worker is None:
                return None
            row = db.execute("""SELECT id FROM tasks WHERE state='ready'
                AND project NOT IN (SELECT project FROM holds)
                AND project NOT IN (SELECT project FROM tasks WHERE state IN ('running','review'))
                ORDER BY priority DESC, steps, id LIMIT 1""").fetchone()
            if not row:
                return None
            task = row[0]
            db.execute(
                """UPDATE tasks SET state='running', worker=?, claim=?, started=?
                          WHERE id=?""",
                (worker, uuid4().hex, self.clock(), task),
            )
            self._log(db, task, "running", worker)
            return dict(
                db.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
            )

    def finish(self, job, outcome, note, checkpoint=None):
        """Only an explicitly unstarted step is safe to retry on another worker."""
        state = {
            "done": "done",
            "more": "ready",
            "waiting": "waiting",
            "unavailable": "ready",
            "review": "review",
        }.get(outcome)
        if not state or not isinstance(note, str) or not note.strip():
            raise ValueError("Expected a known outcome and non-empty note")
        if checkpoint is not None and not isinstance(checkpoint, str):
            raise ValueError("Checkpoint must be text")
        if outcome == "more" and (not checkpoint or checkpoint == job["checkpoint"]):
            raise ValueError("Continuation needs a new checkpoint")
        if outcome == "unavailable" and checkpoint is not None:
            raise ValueError("Unavailable workers cannot advance a task")
        if outcome == "more" and job["consecutive"] >= 9:
            state = "waiting"
            note = f"Step limit reached. Inspect checkpoint before continuing. {note}"
            outcome = "waiting"
        with self._transaction() as db:
            updated = db.execute(
                """UPDATE tasks SET state=?, note=?, claim=NULL,
                    checkpoint=COALESCE(?, checkpoint), steps=steps+?, consecutive=consecutive+?
                    WHERE id=? AND claim=? AND state='running'""",
                (
                    state,
                    note,
                    checkpoint,
                    outcome != "unavailable",
                    outcome == "more",
                    job["id"],
                    job["claim"],
                ),
            )
            if not updated.rowcount:
                raise ValueError("Expired claim")
            if outcome == "unavailable":
                db.execute(
                    "INSERT OR REPLACE INTO unavailable VALUES(?,?)",
                    (job["worker"], self.clock() + 300),
                )
            self._log(db, job["id"], outcome, note)

    def resolve(self, task, decision, note, *, stopped_claim=None):
        """The operator verifies any interrupted work before permitting a retry."""
        if decision not in ("retry", "done") or not note.strip():
            raise ValueError("Use retry or done with a note")
        with self._transaction() as db:
            state = "ready" if decision == "retry" else "done"
            changed = db.execute(
                """UPDATE tasks SET state=?, decision=?, claim=NULL, consecutive=0
                WHERE id=? AND (state IN ('waiting','review')
                  OR (state='running' AND claim=?))""",
                (state, note, task, stopped_claim),
            )
            if not changed.rowcount:
                raise ValueError(
                    "Check task state. Interrupted work requires its stopped claim ID"
                )
            self._log(db, task, decision, note)
