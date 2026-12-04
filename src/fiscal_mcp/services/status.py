from typing import Any

from ..core.errors import to_plain
from ..core.registry import Environment, Registry
from ..core.transport import build_client, call_service


def service_status(
    registry: Registry,
    service: str,
    environment: Environment,
    wsdl_cache_ttl: int = 300,
) -> dict[str, Any]:
    """Ask a service whether it is up, with its dummy method. Needs no certificate."""
    mapping = registry.service(service).mapping("dummy")
    client, transport = build_client(registry.service(service).url(environment), wsdl_cache_ttl)
    result = call_service(client, transport, mapping.method, {})
    return {"service": service, "environment": environment.value, "status": to_plain(result.response)}
