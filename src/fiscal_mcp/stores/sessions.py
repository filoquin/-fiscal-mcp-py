"""Sessions and their WSAA tickets, kept in SQLite.

Token and sign are encrypted with AES-GCM. In this iteration the key is a file
next to the database; it protects a copied database, not a copied data dir.
"""

import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..core.errors import SessionError
from ..core.registry import Environment
from ..core.wsaa import RENEW_MARGIN, Ticket

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    cuit TEXT NOT NULL,
    environment TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket (
    session_id TEXT NOT NULL REFERENCES session(id) ON DELETE CASCADE,
    service TEXT NOT NULL,
    credentials BLOB NOT NULL,
    cert_fingerprint TEXT NOT NULL,
    generation_time TEXT NOT NULL,
    expiration_time TEXT NOT NULL,
    PRIMARY KEY (session_id, service)
);
CREATE INDEX IF NOT EXISTS ticket_reuse ON ticket (cert_fingerprint, service);
"""


@dataclass(frozen=True)
class Session:
    id: str
    client_id: str
    cuit: str
    environment: Environment
    created_at: datetime
    tickets: dict[str, Ticket] = field(default_factory=dict)


def _private_file(path: Path) -> None:
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)


class SqliteSessionStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db_path = db_path
        _private_file(db_path)
        self._aead = AESGCM(self._load_key(db_path.with_suffix(".key")))
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)

    @staticmethod
    def _load_key(path: Path) -> bytes:
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as file:
                file.write(AESGCM.generate_key(bit_length=256))
        return path.read_bytes()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _encrypt(self, session_id: str, service: str, ticket: Ticket) -> bytes:
        nonce = secrets.token_bytes(12)
        data = f"{ticket.token}\n{ticket.sign}".encode()
        return nonce + self._aead.encrypt(nonce, data, f"{session_id}/{service}".encode())

    def _decrypt(self, session_id: str, service: str, blob: bytes) -> tuple[str, str]:
        data = self._aead.decrypt(blob[:12], blob[12:], f"{session_id}/{service}".encode())
        token, _sep, sign = data.decode().partition("\n")
        return token, sign

    def create(self, client_id: str, cuit: str, environment: Environment) -> Session:
        session = Session(
            id=secrets.token_urlsafe(16),
            client_id=client_id,
            cuit=cuit,
            environment=environment,
            created_at=datetime.now().astimezone(),
        )
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT INTO session VALUES (?, ?, ?, ?, ?)",
                (session.id, client_id, cuit, environment.value, session.created_at.isoformat()),
            )
        return session

    def get(self, session_id: str, client_id: str) -> Session:
        """The session, only for the client that created it."""
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, client_id, cuit, environment, created_at FROM session WHERE id = ?",
                (session_id,),
            ).fetchone()
            # same message for a missing session and someone else's: do not confirm it exists
            if row is None or not secrets.compare_digest(row[1], client_id):
                raise SessionError(f"Unknown session '{session_id}'")
            ticket_rows = conn.execute(
                "SELECT service, credentials, generation_time, expiration_time FROM ticket "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        tickets = {}
        for service, blob, generation, expiration in ticket_rows:
            token, sign = self._decrypt(session_id, service, blob)
            tickets[service] = Ticket(
                service=service,
                token=token,
                sign=sign,
                generation_time=datetime.fromisoformat(generation),
                expiration_time=datetime.fromisoformat(expiration),
            )
        return Session(
            id=row[0],
            client_id=row[1],
            cuit=row[2],
            environment=Environment(row[3]),
            created_at=datetime.fromisoformat(row[4]),
            tickets=tickets,
        )

    def list(self, client_id: str) -> list[Session]:
        """Sessions of a client, newest first."""
        with closing(self._connect()) as conn:
            ids = [
                row[0]
                for row in conn.execute(
                    "SELECT id FROM session WHERE client_id = ? ORDER BY created_at DESC", (client_id,)
                )
            ]
        return [self.get(session_id, client_id) for session_id in ids]

    def save_ticket(self, session_id: str, ticket: Ticket, cert_fingerprint: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO ticket VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    ticket.service,
                    self._encrypt(session_id, ticket.service, ticket),
                    cert_fingerprint,
                    ticket.generation_time.isoformat(),
                    ticket.expiration_time.isoformat(),
                ),
            )

    def find_valid_ticket(
        self, cert_fingerprint: str, service: str, environment: Environment
    ) -> Ticket | None:
        """A ticket of the same certificate, service and environment still in force, from any session.

        WSAA refuses a new login while one is in force, so it has to be reused.
        """
        limit = (datetime.now().astimezone() + RENEW_MARGIN).timestamp()
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT t.session_id, t.credentials, t.generation_time, t.expiration_time "
                "FROM ticket t JOIN session s ON s.id = t.session_id "
                "WHERE t.cert_fingerprint = ? AND t.service = ? AND s.environment = ?",
                (cert_fingerprint, service, environment.value),
            ).fetchall()
        for session_id, blob, generation, expiration in rows:
            expiration_time = datetime.fromisoformat(expiration)
            if expiration_time.timestamp() > limit:
                token, sign = self._decrypt(session_id, service, blob)
                return Ticket(service, token, sign, datetime.fromisoformat(generation), expiration_time)
        return None

    def delete(self, session_id: str, client_id: str) -> None:
        self.get(session_id, client_id)
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM session WHERE id = ?", (session_id,))
