"""Services and mappings of the contract, loaded from the package data."""

from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from importlib.resources import files
from typing import Any

import yaml

WSAA_CODE = "LoginCms"


class Environment(StrEnum):
    HOMOLOGATION = "homologation"
    PRODUCTION = "production"


@dataclass(frozen=True)
class Mapping:
    service: str
    code: str
    name: str
    method: str
    auth_style: str
    batch_limit: int = 1
    batch_response_path: str | None = None
    lines: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Service:
    code: str
    name: str
    urls: dict[Environment, str]
    mappings: dict[str, Mapping] = field(default_factory=dict)

    def url(self, environment: Environment) -> str:
        return self.urls[environment]

    def mapping(self, code: str) -> Mapping:
        try:
            return self.mappings[code]
        except KeyError:
            raise KeyError(f"The service {self.code} has no '{code}' mapping") from None


@dataclass(frozen=True)
class DocumentType:
    """A voucher type of ARCA, as l10n_ar describes it."""

    code: int
    name: str
    letter: str | None = None
    kind: str | None = None  # invoice, debit_note or credit_note


@dataclass(frozen=True)
class Registry:
    services: dict[str, Service]
    document_types: dict[int, DocumentType] = field(default_factory=dict)

    def document_type(self, code: int) -> DocumentType | None:
        return self.document_types.get(code)

    def service(self, code: str) -> Service:
        try:
            return self.services[code]
        except KeyError:
            raise KeyError(f"Unknown service '{code}'") from None

    def with_dummy(self) -> list[str]:
        """Codes of the services that can be checked without credentials."""
        return sorted(code for code, service in self.services.items() if "dummy" in service.mappings)


def _read(name: str) -> dict[str, Any]:
    return yaml.safe_load(files("fiscal_mcp.contract").joinpath(name).read_text())


MAPPING_FOLDERS = (
    "mappings",  # imported from the Odoo module
    "mappings_local",  # this MCP's own, until they reach the module
)


@cache
def load_registry() -> Registry:
    mappings: dict[str, dict[str, Mapping]] = {}
    for folder in MAPPING_FOLDERS:
        directory = files("fiscal_mcp.contract").joinpath(folder)
        if not directory.is_dir():
            continue
        for entry in sorted(directory.iterdir(), key=lambda e: e.name):
            if not entry.name.endswith(".yaml"):
                continue
            data = _read(f"{folder}/{entry.name}")
            service = mappings.setdefault(data["service"], {})
            for item in data["mappings"]:
                if item["code"] in service:
                    # a local mapping must not hide an imported one without anyone noticing
                    raise ValueError(f"Mapping {data['service']}.{item['code']} is defined twice ({folder})")
                service[item["code"]] = Mapping(
                    service=data["service"],
                    code=item["code"],
                    name=item["name"],
                    method=item["method"],
                    auth_style=item["auth_style"],
                    batch_limit=item.get("batch_limit", 1),
                    batch_response_path=item.get("batch_response_path"),
                    lines=item.get("lines", []),
                )
    services = {
        item["code"]: Service(
            code=item["code"],
            name=item["name"],
            urls={Environment(env): url for env, url in item["urls"].items()},
            mappings=mappings.get(item["code"], {}),
        )
        for item in _read("services.yaml")["services"]
    }
    document_types = {
        item["code"]: DocumentType(
            code=item["code"], name=item["name"], letter=item.get("letter"), kind=item.get("kind")
        )
        for item in _read("document_types.yaml")["document_types"]
    }
    return Registry(services=services, document_types=document_types)
