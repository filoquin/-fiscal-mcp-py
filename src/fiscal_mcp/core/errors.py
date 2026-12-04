from typing import Any

from zeep.helpers import serialize_object


def to_plain(value: Any) -> Any:
    """Answer of a service as plain dicts and lists, ready to return as JSON."""
    return serialize_object(value, target_cls=dict)


class FiscalWsError(Exception):
    """A web service could not be reached, or answered with an error."""


class SessionError(Exception):
    """The session does not exist, expired or belongs to another client."""


class SecretError(Exception):
    """The key material of a secret reference could not be read."""


class AccessDenied(Exception):
    """The client may not use that CUIT or secret."""
