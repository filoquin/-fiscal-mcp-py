from datetime import datetime, timedelta

import pytest

from fiscal_mcp.core.errors import AccessDenied, FiscalWsError, SessionError
from fiscal_mcp.core.registry import Environment, load_registry
from fiscal_mcp.core.wsaa import Ticket
from fiscal_mcp.services import sessions as sessions_module
from fiscal_mcp.services.sessions import SessionService, auth_payload
from fiscal_mcp.stores.clients import Client, JsonClientStore
from fiscal_mcp.stores.secrets import LocalFileSecretStore, SecretResolver
from fiscal_mcp.stores.sessions import SqliteSessionStore

CUIT = "20313932975"
CLIENT = Client(id="dev", cuits=[CUIT], secrets=["local:acme"])


@pytest.fixture
def service(tmp_path, key_pair, monkeypatch):
    cert_pem, key_pem = key_pair
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "acme.crt").write_bytes(cert_pem)
    (secrets_dir / "acme.key").write_bytes(key_pem)
    (secrets_dir / "acme.key").chmod(0o600)

    calls = []

    def fake_login(registry, environment, service, cms, wsdl_cache_ttl=300):
        calls.append(service)
        if service == "wsbfe":
            raise FiscalWsError("coe.notAuthorized")
        now = datetime.now().astimezone()
        return Ticket(service, f"T-{service}", "S", now, now + timedelta(hours=12))

    monkeypatch.setattr(sessions_module, "login", fake_login)
    result = SessionService(
        load_registry(),
        SqliteSessionStore(tmp_path / "sessions.db"),
        SecretResolver(LocalFileSecretStore(secrets_dir)),
    )
    result.calls = calls
    return result


def test_login_and_reuse(service):
    first = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    assert first["services"]["wsfe"]["reused"] is False
    second = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    assert second["services"]["wsfe"]["reused"] is True
    assert service.calls == ["wsfe"]
    assert second["session_id"] == first["session_id"]
    assert (first["reused_session"], second["reused_session"]) == (False, True)


def test_login_adds_services_to_the_session(service):
    first = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    second = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["ws_sr_padron_a5"], "local:acme")
    assert second["session_id"] == first["session_id"]
    assert set(service.info(CLIENT, first["session_id"])["services"]) == {"wsfe", "ws_sr_padron_a5"}
    production = service.login(CLIENT, CUIT, Environment.PRODUCTION, ["wsfe"], "local:acme")
    assert production["session_id"] != first["session_id"]
    other = service.login(
        Client(id="other", cuits=[CUIT], secrets=["local:acme"]),
        CUIT,
        Environment.HOMOLOGATION,
        ["wsfe"],
        "local:acme",
    )
    assert other["session_id"] != first["session_id"]


def test_failed_login_keeps_the_existing_session(service):
    first = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    with pytest.raises(FiscalWsError):
        service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsbfe"], "local:acme")
    assert set(service.info(CLIENT, first["session_id"])["services"]) == {"wsfe"}


def test_partial_and_failed_login(service):
    partial = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe", "wsbfe"], "local:acme")
    assert "error" in partial["services"]["wsbfe"]
    assert set(service.info(CLIENT, partial["session_id"])["services"]) == {"wsfe"}
    with pytest.raises(FiscalWsError, match="No service could log in"):
        service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsbfe"], "local:acme")


@pytest.mark.parametrize(
    ("cuit", "secret", "error"),
    [
        ("30111111118", "local:acme", AccessDenied),
        (CUIT, "local:other", AccessDenied),
        ("2031393297", "local:acme", ValueError),
    ],
)
def test_login_refused(service, cuit, secret, error):
    with pytest.raises(error):
        service.login(CLIENT, cuit, Environment.HOMOLOGATION, ["wsfe"], secret)
    assert service.calls == []


def test_login_refuses_wsaa_itself(service):
    with pytest.raises(ValueError):
        service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["LoginCms"], "local:acme")


def test_session_of_another_client(service):
    opened = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    with pytest.raises(SessionError):
        service.info(Client(id="other", cuits=[CUIT]), opened["session_id"])


def test_revoked_cuit_closes_access(service):
    opened = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    with pytest.raises(AccessDenied):
        service.info(Client(id="dev", cuits=[]), opened["session_id"])


def test_call_needs_a_ticket_for_the_service(service):
    opened = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    mapping = load_registry().service("ws_sr_padron_a5").mapping("person")
    with pytest.raises(SessionError, match="no ticket for ws_sr_padron_a5"):
        service.call(CLIENT, opened["session_id"], mapping, {})


def test_auth_payload_styles():
    now = datetime.now().astimezone()
    ticket = Ticket("wsfe", "T", "S", now, now)
    assert auth_payload("none", ticket, CUIT) == {}
    assert auth_payload("plain", ticket, CUIT) == {"token": "T", "sign": "S", "cuitRepresentada": CUIT}
    assert auth_payload("request", ticket, CUIT)["authRequest"]["token"] == "T"
    assert auth_payload("block", ticket, CUIT) == {"Auth": {"Token": "T", "Sign": "S", "Cuit": CUIT}}


def test_client_store(tmp_path):
    store = JsonClientStore(tmp_path / "clients.json")
    token = store.add(CLIENT)
    assert store.verify(token) == CLIENT
    assert store.verify(token + "x") is None
    assert token not in (tmp_path / "clients.json").read_text()
    assert oct((tmp_path / "clients.json").stat().st_mode & 0o777) == "0o600"
    store.remove("dev")
    assert store.verify(token) is None


def test_find_sessions_by_cuit(service):
    two = Client(id="dev", cuits=[CUIT, "30111111118"], secrets=["local:acme"])
    first = service.login(two, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    service.login(two, "30111111118", Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    service.login(two, CUIT, Environment.HOMOLOGATION, ["wsfe"], "local:acme")
    found = service.find(two, CUIT, Environment.HOMOLOGATION)
    assert [s["session_id"] for s in found] == [first["session_id"]]
    assert service.find(two, CUIT, Environment.PRODUCTION) == []
    assert service.find(Client(id="other", cuits=[CUIT]), CUIT, Environment.HOMOLOGATION) == []
    with pytest.raises(AccessDenied):
        service.find(CLIENT, "30111111118", Environment.HOMOLOGATION)


def test_login_with_the_only_certificate(service):
    opened = service.login(CLIENT, CUIT, Environment.HOMOLOGATION, ["wsfe"])
    assert "wsfe" in opened["services"]
    many = Client(id="dev", cuits=[CUIT], secrets=["local:acme", "local:other"])
    with pytest.raises(ValueError, match="secret_ref is missing"):
        service.login(many, CUIT, Environment.HOMOLOGATION, ["wsfe"])
