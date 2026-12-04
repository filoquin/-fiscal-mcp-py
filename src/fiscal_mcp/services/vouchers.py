from typing import Any

from ..core.errors import FiscalWsError, to_plain
from ..core.mapping import build
from ..stores.clients import Client
from .sessions import SessionService

VOUCHER_SERVICES = ("wsfe", "wsfex", "wsbfe")

# where each service reports errors inside a successful SOAP answer
ERROR_PATHS = {
    "wsfe": ("Errors", "Err"),
    "wsfex": ("FEXErr",),
    "wsbfe": ("BFEErr",),
}


def raise_service_errors(service: str, answer: dict[str, Any]) -> None:
    node: Any = answer
    for key in ERROR_PATHS[service]:
        node = node.get(key) if isinstance(node, dict) else None
    errors = node if isinstance(node, list) else [node] if node else []
    errors = [e for e in errors if e and str(e.get("ErrCode", e.get("Code", "0"))) != "0"]
    if errors:
        raise FiscalWsError(
            "; ".join(f"{e.get('ErrCode', e.get('Code'))}: {e.get('ErrMsg', e.get('Msg'))}" for e in errors)
        )


def get_last_voucher(
    sessions: SessionService,
    client: Client,
    session_id: str,
    service: str,
    pos: int,
    voucher_type: int,
) -> dict[str, Any]:
    """Number of the last voucher authorized for a point of sale and voucher type."""
    if service not in VOUCHER_SERVICES:
        raise ValueError(f"Unknown voucher service '{service}'")
    definition = sessions.registry.service(service)
    request = definition.mapping("last_invoice")
    # the mapping still reads the point of sale as the Odoo journal field
    payload = build(request, {"l10n_ar_afip_pos_number": pos}, {"document_type_code": voucher_type})
    result = sessions.call(client, session_id, request, payload)
    answer = to_plain(result.response) or {}
    raise_service_errors(service, answer)
    values = build(definition.mapping("last_invoice_response"), answer)
    return {"service": service, "pos": pos, "voucher_type": voucher_type, "last_number": values.get("number")}


# wsfe answers "no results" as an error
NO_RESULTS = "602"


def get_points_of_sale(sessions: SessionService, client: Client, session_id: str) -> dict[str, Any]:
    """Points of sale enabled in ARCA for electronic invoicing (wsfe)."""
    mapping = sessions.registry.service("wsfe").mapping("point_of_sale")
    answer = to_plain(sessions.call(client, session_id, mapping, {}).response) or {}
    errors = (answer.get("Errors") or {}).get("Err") or []
    if any(str(e.get("Code")) == NO_RESULTS for e in errors):
        return {"points_of_sale": []}
    raise_service_errors("wsfe", answer)
    items = ((answer.get("ResultGet") or {}).get("PtoVenta")) or []
    return {
        "points_of_sale": [
            {
                "number": item.get("Nro"),
                "emission_type": item.get("EmisionTipo"),
                "blocked": item.get("Bloqueado") == "S",
                "closed_on": item.get("FchBaja") if item.get("FchBaja") not in (None, "NULL") else None,
            }
            for item in items
        ]
    }


def get_voucher(
    sessions: SessionService,
    client: Client,
    session_id: str,
    pos: int,
    voucher_type: int,
    number: int,
) -> dict[str, Any]:
    """A voucher as ARCA has it (wsfe): result, CAE, receiver and amounts."""
    definition = sessions.registry.service("wsfe")
    request = definition.mapping("invoice_query")
    # the mapping still reads the point of sale as the Odoo journal field
    payload = build(
        request, {"l10n_ar_afip_pos_number": pos}, {"document_type_code": voucher_type, "number": number}
    )
    answer = to_plain(sessions.call(client, session_id, request, payload).response) or {}
    errors = (answer.get("Errors") or {}).get("Err") or []
    if any(str(e.get("Code")) == NO_RESULTS for e in errors):
        raise FiscalWsError(f"ARCA has no voucher {voucher_type} {pos}-{number}")
    raise_service_errors("wsfe", answer)
    values = build(definition.mapping("invoice_query_response"), answer)

    def day(key: str) -> str | None:
        return values[key].isoformat() if values.get(key) else None

    def number_or_none(key: str) -> int | None:
        return int(values[key]) if values.get(key) not in (None, "") else None

    # same names as the input of wsfe_authorize_voucher, not the Odoo ones of the mapping
    return {
        "pos": pos,
        "voucher_type": number_or_none("document_type_code"),
        "number": values.get("number"),
        "concept": number_or_none("concept"),
        "issue_date": day("date"),
        "result": values.get("result"),
        "auth_mode": values.get("auth_mode"),
        "cae": values.get("auth_code"),
        "cae_due": day("auth_code_due"),
        "receiver": {
            "doc_type": number_or_none("document_code"),
            "doc_number": values.get("document_number"),
        },
        "totals": {
            "net": values.get("untaxed"),
            "vat": values.get("vat_amount"),
            "untaxed": values.get("not_taxed"),
            "exempt": values.get("exempt"),
            "tributes": values.get("tributes_amount"),
            "total": values.get("total"),
        },
        "vat": [
            {"rate_id": item.get("Id"), "base": item.get("BaseImp"), "amount": item.get("Importe")}
            for item in values.get("vat_items") or []
        ],
        "currency": values.get("currency_code"),
        "currency_rate": values.get("currency_rate"),
    }


# mapping code → element of ResultGet that holds the rows
PARAM_TABLES = {
    "document_types": "DocTipo",
    "voucher_types": "CbteTipo",
    "vat_rates": "IvaTipo",
    "currencies": "Moneda",
    "tribute_types": "TributoTipo",
    "receiver_vat_conditions": "CondicionIvaReceptor",
}


def _date_or_none(value: Any) -> str | None:
    return None if value in (None, "", "NULL") else str(value)


def get_param_table(
    sessions: SessionService,
    client: Client,
    session_id: str,
    table: str,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Rows of a wsfe parameter table (FEParamGet*): id, description and validity."""
    mapping = sessions.registry.service("wsfe").mapping(table)
    payload = build(mapping, {}, extra or {})
    answer = to_plain(sessions.call(client, session_id, mapping, payload).response) or {}
    raise_service_errors("wsfe", answer)
    rows = []
    for item in (answer.get("ResultGet") or {}).get(PARAM_TABLES[table]) or []:
        row = {"id": item.get("Id"), "description": item.get("Desc")}
        if "FchDesde" in item:
            row["valid_from"] = _date_or_none(item.get("FchDesde"))
            row["valid_to"] = _date_or_none(item.get("FchHasta"))
        if "Cmp_Clase" in item:
            row["voucher_classes"] = item.get("Cmp_Clase")
        rows.append(row)
    return rows


def get_document_types(sessions: SessionService, client: Client, session_id: str) -> dict[str, Any]:
    """Receiver document types ARCA accepts in wsfe (CUIT, DNI, unidentified…)."""
    return {"document_types": get_param_table(sessions, client, session_id, "document_types")}
