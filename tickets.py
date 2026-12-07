"""Persistent support queue for Discord tickets and Minecraft reports."""

import sqlite3
from contextlib import closing, contextmanager


class Tickets:
    def __init__(self, path):
        self.path = path
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY,
                    source TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_ticket
                    ON tickets(source) WHERE status != 'closed';
                CREATE TABLE IF NOT EXISTS ticket_events (
                    id INTEGER PRIMARY KEY,
                    ticket INTEGER NOT NULL REFERENCES tickets(id),
                    actor TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            yield db

    def register(self, source, subject):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id FROM tickets WHERE source = ? AND status != 'closed'", (source,)
            ).fetchone()
            if row:
                return row[0], False
            cursor = db.execute("INSERT INTO tickets(source, subject) VALUES (?, ?)", (source, subject))
            return cursor.lastrowid, True

    def active(self):
        with self.connection() as db:
            return db.execute("""
                SELECT id, subject, status FROM tickets WHERE status != 'closed'
                ORDER BY id LIMIT 15
            """).fetchall()

    def update(self, number, status, actor):
        if status not in {"working", "closed"}:
            raise ValueError("Неизвестный статус заявки")
        with self.connection() as db:
            cursor = db.execute("""
                UPDATE tickets SET status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status NOT IN (?, 'closed')
            """, (status, number, status))
            if cursor.rowcount:
                db.execute(
                    "INSERT INTO ticket_events(ticket, actor, status) VALUES (?, ?, ?)",
                    (number, str(actor), status),
                )
            return bool(cursor.rowcount)
