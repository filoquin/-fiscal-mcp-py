"""Login, sessions and authenticated calls to the services."""

import re
import threading
from collections import defaultdict
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes

from ..core.errors import AccessDenied, FiscalWsError, SessionError
from ..core.registry import WSAA_CODE, Environment, Mapping, Registry
from ..core.transport import CallResult, build_client, call_service
from ..core.wsaa import Ticket, build_tra, login, sign_tra
from ..stores.clients import Client
from ..stores.secrets import SecretResolver
from ..stores.sessions import Session, SqliteSessionStore

CUIT = re.compile(r"^\d{11}$")


def cert_fingerprint(cert_pem: bytes) -> str:
    return x509.load_pem_x509_certificate(cert_pem).fingerprint(hashes.SHA256()).hex()


def auth_payload(style: str, ticket: Ticket, cuit: str) -> dict[str, Any]:
    """Credentials, in the shape the called method expects them."""
    if style == "none":
        return {}
    credentials = {"token": ticket.token, "sign": ticket.sign, "cuitRepresentada": cuit}
    if style == "plain":
        return credentials
    if style == "request":
        return {"authRequest": credentials}
    return {"Auth": {"Token": ticket.token, "Sign": ticket.sign, "Cuit": cuit}}


def ticket_info(ticket: Ticket) -> dict[str, Any]:
    return {
        "expires_at": ticket.expiration_time.isoformat(),
        "valid": ticket.is_valid(),
    }


def session_info(session: Session) -> dict[str, Any]:
    return {
        "session_id": session.id,
        "cuit": session.cuit,
        "environment": session.environment.value,
        "created_at": session.created_at.isoformat(),
        "services": {service: ticket_info(ticket) for service, ticket in session.tickets.items()},
    }


class SessionService:
    def __init__(
        self,
        registry: Registry,
        sessions: SqliteSessionStore,
        secrets: SecretResolver,
        wsdl_cache_ttl: int = 300,
    ):
        self.registry = registry
        self.sessions = sessions
        self.secrets = secrets
        self.wsdl_cache_ttl = wsdl_cache_ttl
        self._locks: defaultdict[tuple[str, str, Environment], threading.Lock] = defaultdict(threading.Lock)
        self._locks_guard = threading.Lock()

    def _lock(self, fingerprint: str, service: str, environment: Environment) -> threading.Lock:
        with self._locks_guard:
            return self._locks[fingerprint, service, environment]

    def _check_services(self, services: list[str]) -> None:
        if not services:
            raise ValueError("Ask for at least one service")
        for service in services:
            if service == WSAA_CODE:
                raise ValueError("WSAA is not a service to log in to")
            self.registry.service(service)

    def login(
        self,
        client: Client,
        cuit: str,
        environment: Environment,
        services: list[str],
        secret_ref: str | None = None,
    ) -> dict[str, Any]:
        """Open a session and get a ticket for each service, reusing one still in force.

        A client keeps one session per CUIT and environment: a new login adds the services to it.
        """
        if not CUIT.match(cuit):
            raise ValueError(f"Invalid CUIT '{cuit}': 11 digits, no dashes")
        if not client.may_use_cuit(cuit):
            raise AccessDenied(f"The client '{client.id}' may not operate the CUIT {cuit}")
        if secret_ref is None:
            # the only certificate of the client is the obvious one; otherwise the person has to say it
            if len(client.secrets) != 1:
                raise ValueError("secret_ref is missing: ask the person where the certificate is")
            secret_ref = client.secrets[0]
        if not client.may_use_secret(secret_ref):
            raise AccessDenied(f"The client '{client.id}' may not use the secret '{secret_ref}'")
        self._check_services(services)

        material = self.secrets.get(secret_ref)
        fingerprint = cert_fingerprint(material.cert_pem)
        existing = next(
            (s for s in self.sessions.list(client.id) if s.cuit == cuit and s.environment == environment),
            None,
        )
        session = existing or self.sessions.create(client.id, cuit, environment)
        results: dict[str, Any] = {}
        for service in services:
            try:
                with self._lock(fingerprint, service, environment):
                    ticket = self.sessions.find_valid_ticket(fingerprint, service, environment)
                    reused = ticket is not None
                    if ticket is None:
                        cms = sign_tra(
                            build_tra(service), material.cert_pem, material.key_pem, material.password
                        )
                        ticket = login(self.registry, environment, service, cms, self.wsdl_cache_ttl)
                    self.sessions.save_ticket(session.id, ticket, fingerprint)
                results[service] = {**ticket_info(ticket), "reused": reused}
            except FiscalWsError as error:
                results[service] = {"error": str(error)}

        if all("error" in result for result in results.values()):
            if existing is None:
                self.sessions.delete(session.id, client.id)
            raise FiscalWsError("No service could log in: " + "; ".join(r["error"] for r in results.values()))
        return {
            "session_id": session.id,
            "cuit": cuit,
            "environment": environment.value,
            "reused_session": existing is not None,
            "services": results,
        }

    def get(self, client: Client, session_id: str) -> Session:
        session = self.sessions.get(session_id, client.id)
        # the client config may have changed since the login
        if not client.may_use_cuit(session.cuit):
            raise AccessDenied(f"The client '{client.id}' may no longer operate the CUIT {session.cuit}")
        return session

    def info(self, client: Client, session_id: str) -> dict[str, Any]:
        return session_info(self.get(client, session_id))

    def find(self, client: Client, cuit: str, environment: Environment) -> list[dict[str, Any]]:
        """Sessions of the client for one CUIT and environment, with their tickets still in force.

        Asking by CUIT keeps the server from telling which other CUITs have open sessions.
        """
        if not CUIT.match(cuit):
            raise ValueError(f"Invalid CUIT '{cuit}': 11 digits, no dashes")
        if not client.may_use_cuit(cuit):
            raise AccessDenied(f"The client '{client.id}' may not operate the CUIT {cuit}")
        result = []
        for session in self.sessions.list(client.id):
            if session.cuit != cuit or session.environment != environment:
                continue
            info = session_info(session)
            info["services"] = {k: v for k, v in info["services"].items() if v["valid"]}
            if info["services"]:
                result.append(info)
        return result

    def logout(self, client: Client, session_id: str) -> None:
        self.sessions.delete(session_id, client.id)

    def call(self, client: Client, session_id: str, mapping: Mapping, payload: dict[str, Any]) -> CallResult:
        """Call the method of a mapping with the credentials of the session."""
        session = self.get(client, session_id)
        ticket = session.tickets.get(mapping.service)
        if ticket is None:
            raise SessionError(f"The session has no ticket for {mapping.service}: log in to it")
        if not ticket.is_valid():
            raise SessionError(f"The ticket for {mapping.service} expired: log in again")
        auth = auth_payload(mapping.auth_style, ticket, session.cuit)
        if mapping.auth_style == "inline":
            # the export and fiscal bond services take the parameters inside the credentials block
            auth["Auth"].update(payload)
            full_payload = auth
        else:
            full_payload = {**auth, **payload}
        url = self.registry.service(mapping.service).url(session.environment)
        soap_client, transport = build_client(url, self.wsdl_cache_ttl)
        return call_service(soap_client, transport, mapping.method, full_payload)
