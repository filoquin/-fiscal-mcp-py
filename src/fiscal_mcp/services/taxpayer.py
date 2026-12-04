from typing import Any

from ..core.errors import to_plain
from ..stores.clients import Client
from .sessions import CUIT, SessionService

SERVICE = "ws_sr_padron_a5"


def get_taxpayer(sessions: SessionService, client: Client, session_id: str, cuit: str) -> dict[str, Any]:
    """Census data of a taxpayer (padrón alcance 5)."""
    if not CUIT.match(cuit):
        raise ValueError(f"Invalid CUIT '{cuit}': 11 digits, no dashes")
    mapping = sessions.registry.service(SERVICE).mapping("person")
    result = sessions.call(client, session_id, mapping, {"idPersona": int(cuit)})
    return to_plain(result.response) or {}
