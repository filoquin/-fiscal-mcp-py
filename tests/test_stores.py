import sqlite3
import stat
from datetime import datetime, timedelta

import pytest

from fiscal_mcp.core.errors import SecretError, SessionError
from fiscal_mcp.core.registry import Environment
from fiscal_mcp.core.wsaa import Ticket
from fiscal_mcp.stores.secrets import LocalFileSecretStore, SecretResolver
from fiscal_mcp.stores.sessions import SqliteSessionStore


def make_ticket(service="wsfe"):
    now = datetime.now().astimezone()
    return Ticket(service, "TOKEN-123", "SIGN-456", now, now + timedelta(hours=12))


@pytest.fixture
def store(tmp_path):
    return SqliteSessionStore(tmp_path / "data" / "sessions.db")


def test_session_files_are_private(store):
    for path in (store.db_path, store.db_path.with_suffix(".key")):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_session_round_trip(store):
    session = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    store.save_ticket(session.id, make_ticket(), "fp")
    loaded = store.get(session.id, "client-a")
    assert loaded.cuit == "20111111112"
    assert loaded.environment is Environment.HOMOLOGATION
    assert loaded.tickets["wsfe"].token == "TOKEN-123"
    assert loaded.tickets["wsfe"].sign == "SIGN-456"


def test_credentials_are_encrypted_at_rest(store):
    session = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    store.save_ticket(session.id, make_ticket(), "fp")
    raw = store.db_path.read_bytes()
    assert b"TOKEN-123" not in raw
    assert b"SIGN-456" not in raw


def test_ticket_cannot_be_moved_to_another_session(store):
    first = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    second = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    store.save_ticket(first.id, make_ticket(), "fp")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE ticket SET session_id = ?", (second.id,))
    with pytest.raises(Exception):  # noqa: B017 - AES-GCM rejects the other associated data
        store.get(second.id, "client-a")


def test_find_valid_ticket_across_sessions(store):
    first = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    store.save_ticket(first.id, make_ticket(), "fp-1")
    found = store.find_valid_ticket("fp-1", "wsfe", Environment.HOMOLOGATION)
    assert found and found.token == "TOKEN-123"
    assert store.find_valid_ticket("fp-2", "wsfe", Environment.HOMOLOGATION) is None
    assert store.find_valid_ticket("fp-1", "wsfex", Environment.HOMOLOGATION) is None
    assert store.find_valid_ticket("fp-1", "wsfe", Environment.PRODUCTION) is None


def test_expired_ticket_is_not_reused(store):
    session = store.create("client-a", "20111111112", Environment.HOMOLOGATION)
    old = datetime.now().astimezone() - timedelta(hours=13)
    store.save_ticket(session.id, Ticket("wsfe", "T", "S", old, old + timedelta(hours=12)), "fp-1")
    assert store.find_valid_ticket("fp-1", "wsfe", Environment.HOMOLOGATION) is None


def test_session_belongs_to_its_client(store):
    session = store.create("client-a", "20111111112", Environment.PRODUCTION)
    with pytest.raises(SessionError):
        store.get(session.id, "client-b")
    with pytest.raises(SessionError):
        store.delete(session.id, "client-b")
    store.delete(session.id, "client-a")
    with pytest.raises(SessionError):
        store.get(session.id, "client-a")


@pytest.fixture
def secrets_dir(tmp_path, key_pair):
    cert_pem, key_pem = key_pair
    (tmp_path / "acme.crt").write_bytes(cert_pem)
    key = tmp_path / "acme.key"
    key.write_bytes(key_pem)
    key.chmod(0o600)
    return tmp_path


def test_local_secret(secrets_dir, key_pair):
    material = SecretResolver(LocalFileSecretStore(secrets_dir)).get("local:acme")
    assert (material.cert_pem, material.key_pem) == key_pair


def test_local_secret_rejects_open_key(secrets_dir):
    (secrets_dir / "acme.key").chmod(0o644)
    with pytest.raises(SecretError, match="chmod 600"):
        LocalFileSecretStore(secrets_dir).get("acme")


@pytest.mark.parametrize("name", ["../acme", "a/b", ".hidden", ""])
def test_local_secret_rejects_paths(secrets_dir, name):
    with pytest.raises(SecretError):
        LocalFileSecretStore(secrets_dir).get(name)


@pytest.mark.parametrize("reference", ["acme", "local:", "vault:acme"])
def test_bad_references(secrets_dir, reference):
    with pytest.raises(SecretError):
        SecretResolver(LocalFileSecretStore(secrets_dir)).get(reference)
