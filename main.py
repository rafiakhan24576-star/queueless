"""
Queueless - Intelligent Queue Management System (CloudForge AI Hackathon '26)

Think of a bank: you take a numbered ticket, wait, and a counter calls you.
This API is that ticket machine + the screen above the counters.
"""
import os
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

DB_PATH = os.environ.get("QUEUELESS_DB", "queueless.db")
MIN_SAMPLES = 3  # need this many finished customers before we trust the real average

app = FastAPI(
    title="Queueless",
    description="Digital queues, unique tokens, counters and waiting-time estimates.",
)


# ---------- database helpers ----------
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)  # we control transactions
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS queues (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            prefix TEXT NOT NULL DEFAULT 'A',
            default_service_minutes REAL NOT NULL DEFAULT 5
        );
        CREATE TABLE IF NOT EXISTS counters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL REFERENCES queues(id),
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'          -- open / closed
        );
        CREATE TABLE IF NOT EXISTS tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_id INTEGER NOT NULL REFERENCES queues(id),
            token_number INTEGER NOT NULL,
            token_code TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 0,          -- 0 normal, 1 emergency
            status TEXT NOT NULL DEFAULT 'waiting',       -- waiting/serving/served/skipped/cancelled
            counter_id INTEGER REFERENCES counters(id),
            created_at TEXT NOT NULL,
            called_at TEXT,
            served_at TEXT,
            UNIQUE (queue_id, token_number)               -- no duplicate tokens, ever
        );
        """
    )
    conn.close()


init_db()


def now():
    return datetime.now(timezone.utc).isoformat()


# ---------- request bodies ----------
class QueueIn(BaseModel):
    name: str = Field(examples=["Bank Cashier"])
    prefix: str = Field(default="A", max_length=3)
    default_service_minutes: float = Field(default=5, gt=0)


class CounterIn(BaseModel):
    name: str = Field(examples=["Counter 1"])


class CounterUpdate(BaseModel):
    status: str = Field(pattern="^(open|closed)$")


class TokenIn(BaseModel):
    customer_name: str = Field(examples=["Ali"])
    priority: int = Field(default=0, ge=0, le=1, description="0 = normal, 1 = emergency")


# ---------- logic helpers ----------
def get_queue(conn, queue_id: int):
    q = conn.execute("SELECT * FROM queues WHERE id=?", (queue_id,)).fetchone()
    if not q:
        raise HTTPException(404, "Queue not found")
    return q


def avg_service_minutes(conn, q) -> float:
    """Real average from finished customers; falls back to the queue's default guess."""
    row = conn.execute(
        """SELECT COUNT(*) AS n,
                  AVG((julianday(served_at) - julianday(called_at)) * 1440) AS avg_min
           FROM tokens WHERE queue_id=? AND status='served'""",
        (q["id"],),
    ).fetchone()
    if row["n"] >= MIN_SAMPLES and row["avg_min"]:
        return round(row["avg_min"], 2)
    return q["default_service_minutes"]


def open_counters(conn, queue_id: int) -> int:
    n = conn.execute(
        "SELECT COUNT(*) FROM counters WHERE queue_id=? AND status='open'", (queue_id,)
    ).fetchone()[0]
    return max(n, 1)  # avoid dividing by zero


def waiting_list(conn, queue_id: int):
    # emergency first, then first-come-first-served
    return conn.execute(
        """SELECT * FROM tokens WHERE queue_id=? AND status='waiting'
           ORDER BY priority DESC, token_number ASC""",
        (queue_id,),
    ).fetchall()


def token_view(conn, t) -> dict:
    """Token details + live position and wait estimate (recalculated every time)."""
    out = dict(t)
    out["position"] = None
    out["people_ahead"] = None
    out["estimated_wait_minutes"] = None
    if t["status"] == "waiting":
        q = get_queue(conn, t["queue_id"])
        ids = [r["id"] for r in waiting_list(conn, t["queue_id"])]
        ahead = ids.index(t["id"])
        out["position"] = ahead + 1
        out["people_ahead"] = ahead
        out["estimated_wait_minutes"] = round(
            ahead * avg_service_minutes(conn, q) / open_counters(conn, t["queue_id"]), 1
        )
    return out


def change_status(token_id: int, allowed_from: list, new_status: str):
    """Atomic update: only works if the token is in an allowed state -> no double processing."""
    conn = db()
    try:
        extra = ", served_at=:ts" if new_status == "served" else ""
        marks = ",".join("?" * len(allowed_from))
        cur = conn.execute(
            f"UPDATE tokens SET status=?{extra.replace(':ts', '?')} "
            f"WHERE id=? AND status IN ({marks})",
            (new_status, *([now()] if extra else []), token_id, *allowed_from),
        )
        if cur.rowcount == 0:
            t = conn.execute("SELECT status FROM tokens WHERE id=?", (token_id,)).fetchone()
            if not t:
                raise HTTPException(404, "Token not found")
            raise HTTPException(409, f"Cannot do this: token is already '{t['status']}'")
        return token_view(conn, conn.execute("SELECT * FROM tokens WHERE id=?", (token_id,)).fetchone())
    finally:
        conn.close()


# ---------- queues ----------
@app.post("/queues", status_code=201, tags=["Queues"])
def create_queue(body: QueueIn):
    conn = db()
    cur = conn.execute(
        "INSERT INTO queues (name, prefix, default_service_minutes) VALUES (?,?,?)",
        (body.name, body.prefix.upper(), body.default_service_minutes),
    )
    q = get_queue(conn, cur.lastrowid)
    conn.close()
    return dict(q)


@app.get("/queues", tags=["Queues"])
def list_queues():
    conn = db()
    rows = [dict(r) for r in conn.execute("SELECT * FROM queues").fetchall()]
    conn.close()
    return rows


@app.get("/queues/{queue_id}/status", tags=["Queues"])
def queue_status(queue_id: int):
    """The 'screen above the counters': who is being served and who is waiting."""
    conn = db()
    q = get_queue(conn, queue_id)
    serving = conn.execute(
        """SELECT t.token_code, t.customer_name, c.name AS counter
           FROM tokens t JOIN counters c ON c.id = t.counter_id
           WHERE t.queue_id=? AND t.status='serving'""",
        (queue_id,),
    ).fetchall()
    counters = []
    for c in conn.execute("SELECT * FROM counters WHERE queue_id=? ORDER BY id", (queue_id,)).fetchall():
        cur = conn.execute(
            "SELECT id, token_code, customer_name FROM tokens WHERE counter_id=? AND status='serving'",
            (c["id"],),
        ).fetchone()
        counters.append({"id": c["id"], "name": c["name"], "status": c["status"],
                         "serving": dict(cur) if cur else None})
    waiting = [token_view(conn, t) for t in waiting_list(conn, queue_id)]
    result = {
        "queue": q["name"],
        "open_counters": conn.execute(
            "SELECT COUNT(*) FROM counters WHERE queue_id=? AND status='open'", (queue_id,)
        ).fetchone()[0],
        "avg_service_minutes": avg_service_minutes(conn, q),
        "now_serving": [dict(s) for s in serving],
        "counters": counters,
        "waiting_count": len(waiting),
        "waiting": waiting,
    }
    conn.close()
    return result


# ---------- counters ----------
@app.post("/queues/{queue_id}/counters", status_code=201, tags=["Counters"])
def create_counter(queue_id: int, body: CounterIn):
    conn = db()
    get_queue(conn, queue_id)
    cur = conn.execute("INSERT INTO counters (queue_id, name) VALUES (?,?)", (queue_id, body.name))
    c = conn.execute("SELECT * FROM counters WHERE id=?", (cur.lastrowid,)).fetchone()
    conn.close()
    return dict(c)


@app.patch("/counters/{counter_id}", tags=["Counters"])
def update_counter(counter_id: int, body: CounterUpdate):
    """Open or close a counter. Waiting-time estimates change automatically."""
    conn = db()
    cur = conn.execute("UPDATE counters SET status=? WHERE id=?", (body.status, counter_id))
    if cur.rowcount == 0:
        raise HTTPException(404, "Counter not found")
    c = conn.execute("SELECT * FROM counters WHERE id=?", (counter_id,)).fetchone()
    conn.close()
    return dict(c)


@app.post("/counters/{counter_id}/call-next", tags=["Counters"])
def call_next(counter_id: int):
    """A counter calls the next eligible customer (emergency first, then oldest token)."""
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")  # lock: two counters can never grab the same customer
        c = conn.execute("SELECT * FROM counters WHERE id=?", (counter_id,)).fetchone()
        if not c:
            conn.execute("ROLLBACK")
            raise HTTPException(404, "Counter not found")
        if c["status"] != "open":
            conn.execute("ROLLBACK")
            raise HTTPException(409, "Counter is closed")
        busy = conn.execute(
            "SELECT token_code FROM tokens WHERE counter_id=? AND status='serving'", (counter_id,)
        ).fetchone()
        if busy:
            conn.execute("ROLLBACK")
            raise HTTPException(409, f"Finish or skip {busy['token_code']} first")
        nxt = conn.execute(
            """SELECT * FROM tokens WHERE queue_id=? AND status='waiting'
               ORDER BY priority DESC, token_number ASC LIMIT 1""",
            (c["queue_id"],),
        ).fetchone()
        if not nxt:
            conn.execute("ROLLBACK")
            raise HTTPException(404, "Nobody is waiting")
        conn.execute(
            "UPDATE tokens SET status='serving', counter_id=?, called_at=? WHERE id=?",
            (counter_id, now(), nxt["id"]),
        )
        conn.execute("COMMIT")
        return token_view(conn, conn.execute("SELECT * FROM tokens WHERE id=?", (nxt["id"],)).fetchone())
    finally:
        conn.close()


# ---------- tokens / customers ----------
@app.post("/queues/{queue_id}/tokens", status_code=201, tags=["Tokens"])
def take_token(queue_id: int, body: TokenIn):
    """Customer joins the queue and gets a unique token like A-001."""
    conn = db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        q = conn.execute("SELECT * FROM queues WHERE id=?", (queue_id,)).fetchone()
        if not q:
            conn.execute("ROLLBACK")
            raise HTTPException(404, "Queue not found")
        number = conn.execute(
            "SELECT COALESCE(MAX(token_number), 0) + 1 FROM tokens WHERE queue_id=?", (queue_id,)
        ).fetchone()[0]
        code = f"{q['prefix']}-{number:03d}"
        cur = conn.execute(
            """INSERT INTO tokens (queue_id, token_number, token_code, customer_name, priority, created_at)
               VALUES (?,?,?,?,?,?)""",
            (queue_id, number, code, body.customer_name, body.priority, now()),
        )
        conn.execute("COMMIT")
        return token_view(conn, conn.execute("SELECT * FROM tokens WHERE id=?", (cur.lastrowid,)).fetchone())
    finally:
        conn.close()


@app.get("/tokens/{token_id}", tags=["Tokens"])
def get_token(token_id: int):
    conn = db()
    t = conn.execute("SELECT * FROM tokens WHERE id=?", (token_id,)).fetchone()
    if not t:
        raise HTTPException(404, "Token not found")
    out = token_view(conn, t)
    conn.close()
    return out


@app.post("/tokens/{token_id}/serve", tags=["Tokens"])
def serve(token_id: int):
    """Mark as served (only possible while the customer is being served)."""
    return change_status(token_id, ["serving"], "served")


@app.post("/tokens/{token_id}/skip", tags=["Tokens"])
def skip(token_id: int):
    """Customer was called but did not show up."""
    return change_status(token_id, ["serving"], "skipped")


@app.post("/tokens/{token_id}/cancel", tags=["Tokens"])
def cancel(token_id: int):
    """Customer leaves the queue."""
    return change_status(token_id, ["waiting", "serving"], "cancelled")


# ---------- dashboard (the pretty screen) ----------
@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"))
