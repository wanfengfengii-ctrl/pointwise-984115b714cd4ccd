"""Append-only resume log kept alongside the two original stores.

The two stores keep their own commit boundaries: a publication event is
written inside the editorial transaction that persists the official table,
and an airing event is written inside the floor transaction that persists
the first broadcast. A process-wide token, assigned under ``commit_order``
and persisted with each event, records the cross-store commit order so a
reader can merge both streams into one continuous record per session.
"""
import json
from contextlib import contextmanager
from threading import Lock

_commit_lock = Lock()
_token = 0


def initialize_publications(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS timeline_publications (
            token INTEGER PRIMARY KEY NOT NULL,
            session_id TEXT NOT NULL,
            correction_id TEXT,
            group_id TEXT,
            release TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE INDEX IF NOT EXISTS timeline_publication_sessions
        ON timeline_publications (session_id, token)
    ''')


def initialize_airings(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS timeline_airings (
            token INTEGER PRIMARY KEY NOT NULL,
            session_id TEXT NOT NULL,
            receipt TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE INDEX IF NOT EXISTS timeline_airing_sessions
        ON timeline_airings (session_id, token)
    ''')


def recover_token(editor, floor):
    """Restore the commit token from both stores after a restart."""
    global _token
    with _commit_lock:
        published = editor.execute('''
            SELECT COALESCE(MAX(token), 0) FROM timeline_publications
        ''').fetchone()[0]
        aired = floor.execute('''
            SELECT COALESCE(MAX(token), 0) FROM timeline_airings
        ''').fetchone()[0]
        _token = max(published, aired)


@contextmanager
def commit_order():
    """Serialize token assignment with the commit that persists it.

    A transaction that records a resume event must hold this lock from the
    token assignment through its commit, so the persisted token order always
    matches the actual persistent commit order across the two stores.
    """
    with _commit_lock:
        yield


def _next_token():
    global _token
    _token += 1
    return _token


def record_publication(db, session_id, release, correction_id=None, group_id=None):
    """Append a publication event inside the editorial commit that publishes it."""
    db.execute('''
        INSERT INTO timeline_publications (token, session_id, correction_id, group_id, release)
        VALUES (?, ?, ?, ?, ?)
    ''', (_next_token(), session_id, correction_id, group_id, json.dumps(release, ensure_ascii=False)))


def record_airing(db, session_id, receipt):
    """Append an airing event inside the floor commit that records the broadcast."""
    db.execute('''
        INSERT INTO timeline_airings (token, session_id, receipt) VALUES (?, ?, ?)
    ''', (_next_token(), session_id, json.dumps(receipt, ensure_ascii=False)))
