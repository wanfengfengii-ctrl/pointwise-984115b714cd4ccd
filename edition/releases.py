from dataclasses import dataclass

from edition.pairings import Pairing, decode_table, encode_table, table_data
from edition.proofs import read_proof
from script.intake import transaction
from script.sources import Fault
from timeline.journal import commit_order, record_publication


@dataclass(frozen=True)
class Release:
    session_id: str
    proof_id: str
    pairs: tuple[Pairing, ...]

    def as_dict(self):
        return {'session_id': self.session_id, 'proof_id': self.proof_id, 'pairs': table_data(self.pairs)}


def initialize_releases(db):
    db.execute('''
        CREATE TABLE IF NOT EXISTS releases (
            session_id TEXT PRIMARY KEY NOT NULL,
            proof_id TEXT NOT NULL REFERENCES proofs (proof_id),
            pairs TEXT NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS release_settings (
            session_id TEXT PRIMARY KEY NOT NULL REFERENCES releases (session_id),
            timeline INTEGER NOT NULL CHECK (timeline IN (0, 1))
        )
    ''')


def _validate_timeline(timeline):
    if timeline is not None and not isinstance(timeline, bool):
        raise Fault('invalid_timeline')


def publish_release(db, session_id, proof_id, timeline=None):
    _validate_timeline(timeline)
    with commit_order():
        with transaction(db):
            row = db.execute('''
                SELECT proof_id, pairs FROM releases WHERE session_id = ?
            ''', (session_id,)).fetchone()
            if row is not None:
                if row[0] != proof_id:
                    raise Fault('release_conflict', 409)
                if timeline is not None and timeline != timeline_enabled(db, session_id):
                    raise Fault('timeline_conflict', 409)
                return Release(session_id, proof_id, decode_table(row[1]))
            proof = read_proof(db, proof_id)
            db.execute('''
                INSERT INTO releases (session_id, proof_id, pairs) VALUES (?, ?, ?)
            ''', (session_id, proof_id, encode_table(proof.pairs)))
            db.execute('''
                INSERT INTO release_settings (session_id, timeline) VALUES (?, ?)
            ''', (session_id, int(bool(timeline))))
            release = Release(session_id, proof_id, proof.pairs)
            record_publication(db, session_id, release.as_dict())
            return release


def read_release(db, session_id):
    row = db.execute('''
        SELECT proof_id, pairs FROM releases WHERE session_id = ?
    ''', (session_id,)).fetchone()
    if row is None:
        raise Fault('unknown_release', 404)
    return Release(session_id, row[0], decode_table(row[1]))


def timeline_enabled(db, session_id):
    row = db.execute('''
        SELECT timeline FROM release_settings WHERE session_id = ?
    ''', (session_id,)).fetchone()
    # Sessions released before the setting existed are plain sessions.
    return row is not None and bool(row[0])


def save_confirmed_table(db, session_id, pairs):
    cursor = db.execute('UPDATE releases SET pairs = ? WHERE session_id = ?', (encode_table(pairs), session_id))
    if cursor.rowcount != 1:
        raise RuntimeError('cannot publish a missing release')
