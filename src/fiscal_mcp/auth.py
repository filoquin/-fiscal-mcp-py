from mcp.server.auth.provider import AccessToken

from .stores.clients import JsonClientStore


class ClientTokenVerifier:
    """Accepts the bearer tokens of the registered clients."""

    def __init__(self, clients: JsonClientStore):
        self.clients = clients

    async def verify_token(self, token: str) -> AccessToken | None:
        client = self.clients.verify(token)
        if client is None:
            return None
        return AccessToken(token=token, client_id=client.id, scopes=[])
