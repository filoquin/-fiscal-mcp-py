"""Where the server reads the key material named by a secret reference.

The file store is a stand-in for the secret managers of the clients: it keeps
private keys on the server disk, which the real stores will not do.
"""

import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..core.errors import SecretError

NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class KeyMaterial:
    cert_pem: bytes
    key_pem: bytes
    password: bytes | None = None


class SecretStore(Protocol):
    scheme: str

    def get(self, name: str) -> KeyMaterial: ...


class LocalFileSecretStore:
    """`local:<name>` reads <dir>/<name>.crt and <dir>/<name>.key.

    The key must be readable by its owner only.
    """

    scheme = "local"

    def __init__(self, directory: Path):
        self.directory = directory

    def get(self, name: str) -> KeyMaterial:
        if not NAME.match(name) or name.startswith("."):
            raise SecretError(f"Invalid secret name '{name}'")
        cert = self.directory / f"{name}.crt"
        key = self.directory / f"{name}.key"
        for path in (cert, key):
            if not path.is_file():
                raise SecretError(f"The secret '{name}' has no {path.suffix} file")
        if stat.S_IMODE(key.stat().st_mode) & 0o077:
            raise SecretError(f"The key of '{name}' must not be readable by group or others (chmod 600)")
        return KeyMaterial(cert_pem=cert.read_bytes(), key_pem=key.read_bytes())


class SecretResolver:
    """Picks the store of a reference by its scheme: `local:name`, later `bws:id`, `vault:path`…"""

    def __init__(self, *stores: SecretStore):
        self.stores = {store.scheme: store for store in stores}

    def get(self, reference: str) -> KeyMaterial:
        scheme, sep, name = reference.partition(":")
        if not sep or not name:
            raise SecretError(f"Invalid secret reference '{reference}', expected <scheme>:<name>")
        store = self.stores.get(scheme)
        if store is None:
            raise SecretError(f"Unknown secret store '{scheme}'")
        return store.get(name)
