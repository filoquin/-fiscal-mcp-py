"""Clients of the server: their bearer token and what they may use.

Only the SHA-256 of each token is kept: tokens are random, so a plain hash is enough.
"""

import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Client:
    id: str
    cuits: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)

    def may_use_cuit(self, cuit: str) -> bool:
        return cuit in self.cuits

    def may_use_secret(self, reference: str) -> bool:
        return reference in self.secrets


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class JsonClientStore:
    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict[str, dict]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as file:
            json.dump(data, file, indent=2)
        tmp.replace(self.path)

    def add(self, client: Client) -> str:
        """Create or replace a client. Returns its token, which is not stored."""
        token = "fmcp_" + secrets.token_urlsafe(32)
        data = self._read()
        data[client.id] = {"token_sha256": _digest(token), **asdict(client)}
        self._write(data)
        return token

    def remove(self, client_id: str) -> bool:
        data = self._read()
        if data.pop(client_id, None) is None:
            return False
        self._write(data)
        return True

    def list(self) -> list[Client]:
        return [self._client(item) for item in self._read().values()]

    def get(self, client_id: str) -> Client | None:
        item = self._read().get(client_id)
        return self._client(item) if item else None

    def verify(self, token: str) -> Client | None:
        digest = _digest(token)
        for item in self._read().values():
            if secrets.compare_digest(item["token_sha256"], digest):
                return self._client(item)
        return None

    @staticmethod
    def _client(item: dict) -> Client:
        return Client(id=item["id"], cuits=item.get("cuits", []), secrets=item.get("secrets", []))
