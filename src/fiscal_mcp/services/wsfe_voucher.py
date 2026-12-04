"""Electronic invoice without detail (WSFEv1): build the CAE request and send it.

The input is the voucher as the issuer decides it, with amounts already computed.
Only its shape is checked here: which voucher to issue, and whether its amounts
make sense, is business logic that belongs to the guide (skill), and ARCA has the
last word. The adapter turns the voucher into the record the cae_request mapping
was written for (an Odoo invoice) plus its providers, so the mapping stays as
imported; the providers follow those of l10n_ar_fiscal_ws.
"""

import threading
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from ..core.errors import FiscalWsError, to_plain
from ..core.mapping import Providers, build, read_path
from ..core.registry import DocumentType
from ..stores.clients import Client
from .sessions import SessionService
from .vouchers import get_last_voucher

SERVICE = "wsfe"
CENT = Decimal("0.01")
FCE_INVOICE_CODES = (201, 206, 211)
FCE_CREDIT_DEBIT_CODES = (202, 203, 207, 208, 212, 213)
# percentage of each VAT rate id, from FEParamGetTiposIva
VAT_RATES = {
    3: Decimal(0),
    4: Decimal("10.5"),
    5: Decimal(21),
    6: Decimal(27),
    8: Decimal(5),
    9: Decimal("2.5"),
}


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


class Receiver(BaseModel):
    doc_type: int = Field(description="Tipo de documento: 80 CUIT, 86 CUIL, 96 DNI, 99 sin identificar")
    doc_number: str = Field(
        pattern=r"^\d+$", description="Número de documento, sin guiones; 0 si doc_type es 99"
    )
    vat_condition: int = Field(
        description="Condición frente al IVA (ver wsfe_get_receiver_vat_conditions): "
        "1 responsable inscripto, 4 exento, 5 consumidor final, 6 monotributo…"
    )


class VatItem(BaseModel):
    """VAT of one rate. Give the net (base) or the amount with VAT included (gross); the rest is computed."""

    rate_id: int = Field(description="Alícuota (ver wsfe_get_vat_rates): 3 = 0%, 4 = 10,5%, 5 = 21%…")
    base: Decimal | None = Field(default=None, description="Neto gravado de esa alícuota, sin IVA")
    gross: Decimal | None = Field(
        default=None, description="Importe con IVA incluido de esa alícuota, en lugar de base"
    )
    amount: Decimal | None = Field(
        default=None, description="IVA de esa alícuota; si falta, base × alícuota (o gross − base)"
    )

    @model_validator(mode="after")
    def compute(self) -> "VatItem":
        if (self.base is None) == (self.gross is None):
            raise ValueError("give either base (without VAT) or gross (with VAT included)")
        if self.gross is not None and self.amount is not None:
            raise ValueError("with gross the VAT is computed: leave amount out")
        if self.amount is None:
            rate = VAT_RATES.get(self.rate_id)
            if rate is None:
                raise ValueError(f"unknown VAT rate {self.rate_id}: give base and amount")
            if self.gross is not None:
                # the total stays as given; the VAT differs from base × rate by less than a cent
                self.base = cents(self.gross * 100 / (100 + rate))
                self.amount = cents(self.gross) - self.base
            else:
                self.amount = cents(self.base * rate / 100)
        return self


class Tribute(BaseModel):
    tribute_id: int = Field(description="Tipo de tributo (ver wsfe_get_tribute_types)")
    base: Decimal
    rate: Decimal = Field(description="Alícuota en porcentaje")
    amount: Decimal


class RelatedVoucher(BaseModel):
    voucher_type: int
    pos: int
    number: int
    cuit: str | None = Field(default=None, pattern=r"^\d{11}$", description="Por defecto, el CUIT del emisor")
    voucher_date: date | None = None


class Optional_(BaseModel):
    id: str = Field(description="Código ARCA del dato opcional")
    value: str


class WsfeVoucher(BaseModel):
    """A voucher for WSFEv1, with its amounts already computed."""

    pos: int = Field(ge=1, description="Punto de venta")
    voucher_type: int = Field(ge=1, description="Tipo de comprobante (ver wsfe_get_voucher_types)")
    concept: Literal[1, 2, 3] = Field(description="1 productos, 2 servicios, 3 productos y servicios")
    receiver: Receiver
    number: int | None = Field(
        default=None, ge=1, description="Número; si falta, el server usa el último + 1"
    )
    issue_date: date | None = Field(default=None, description="Fecha del comprobante; por defecto, hoy")
    vat: list[VatItem] = Field(default_factory=list, description="IVA por alícuota")
    net: Decimal | None = Field(
        default=None, description="Importe neto. Si falta, la suma de las bases del IVA (en una C, el neto)"
    )
    untaxed: Decimal = Field(default=Decimal(0), description="Importe no gravado")
    exempt: Decimal = Field(default=Decimal(0), description="Importe exento")
    tributes: list[Tribute] = Field(default_factory=list)
    currency: str = Field(default="PES", description="Código ARCA de la moneda (ver wsfe_get_currencies)")
    currency_rate: Decimal = Field(default=Decimal(1), gt=0)
    same_currency_payment: bool = Field(default=False, description="Se cancela en la misma moneda extranjera")
    service_from: date | None = Field(default=None, description="Servicios: inicio del período")
    service_to: date | None = Field(default=None, description="Servicios: fin del período")
    payment_due: date | None = Field(
        default=None,
        description="Servicios y FCE: vencimiento del pago; por defecto, la fecha del comprobante",
    )
    related: list[RelatedVoucher] = Field(default_factory=list, description="NC/ND: comprobantes asociados")
    period_from: date | None = Field(default=None, description="NC/ND sin asociados: inicio del período")
    period_to: date | None = Field(default=None, description="NC/ND sin asociados: fin del período")
    fce_transmission: Literal["SCA", "ADC"] | None = Field(
        default=None, description="FCE: transmisión, SCA (circulación abierta) o ADC (agente de depósito)"
    )
    cbu: str | None = Field(default=None, pattern=r"^\d{22}$", description="FCE: CBU del emisor")
    fce_cancellation: bool | None = Field(default=None, description="NC/ND FCE: si anula la factura")
    optionals: list[Optional_] = Field(default_factory=list, description="Otros datos opcionales de ARCA")


def totals(voucher: WsfeVoucher) -> dict[str, Decimal]:
    taxable = cents(sum((i.base for i in voucher.vat), Decimal(0)))
    vat = cents(sum((i.amount for i in voucher.vat), Decimal(0)))
    tributes = cents(sum((t.amount for t in voucher.tributes), Decimal(0)))
    net = cents(voucher.net) if voucher.net is not None else taxable
    untaxed, exempt = cents(voucher.untaxed), cents(voucher.exempt)
    return {
        "net": net,
        "vat": vat,
        "untaxed": untaxed,
        "exempt": exempt,
        "tributes": tributes,
        "total": net + vat + untaxed + exempt + tributes,
    }


def optionals(voucher: WsfeVoucher) -> list[dict[str, str]]:
    """The optionals given, plus those of the MiPyME documents (as _l10n_ar_fiscal_provider_optionals)."""
    values = [{"Id": o.id, "Valor": o.value} for o in voucher.optionals]
    given = {o.id for o in voucher.optionals}

    def add(code: str, value: str | None) -> None:
        if value is not None and code not in given:
            values.append({"Id": code, "Valor": value})

    if voucher.voucher_type in FCE_INVOICE_CODES:
        add("27", voucher.fce_transmission)
        add("2101", voucher.cbu)
    if voucher.voucher_type in FCE_CREDIT_DEBIT_CODES and voucher.fce_cancellation is not None:
        add("22", "S" if voucher.fce_cancellation else "N")
    return values


def adapt(
    voucher: WsfeVoucher,
    number: int,
    today: date,
    document_type: DocumentType | None,
    issuer_cuit: str,
) -> tuple[dict[str, Any], Providers]:
    """The voucher as the Odoo invoice the mapping reads, and the providers it calls."""
    amounts_by_kind = totals(voucher)
    invoice_date = voucher.issue_date or today
    foreign = voucher.currency != "PES"
    kind = document_type.kind if document_type else None
    record = {
        "journal_id": {"l10n_ar_afip_pos_number": voucher.pos},
        "l10n_latam_document_type_id": {
            "code": str(voucher.voucher_type),
            "l10n_ar_letter": document_type.letter if document_type else None,
            "internal_type": kind,
        },
        # Odoo keeps the concept as a selection of strings
        "l10n_ar_afip_concept": str(voucher.concept),
        "invoice_date": invoice_date,
        "amount_total": amounts_by_kind["total"],
        "amount_untaxed": amounts_by_kind["net"],
        "l10n_ar_afip_service_start": voucher.service_from,
        "l10n_ar_afip_service_end": voucher.service_to,
        "currency_id": {"l10n_ar_afip_code": voucher.currency},
        "l10n_ar_fiscal_payment_foreign_currency": "S" if foreign and voucher.same_currency_payment else "N",
        "partner_id": {"l10n_ar_afip_responsibility_type_id": {"code": voucher.receiver.vat_condition}},
        "l10n_ar_fiscal_period_from": voucher.period_from,
        "l10n_ar_fiscal_period_to": voucher.period_to,
        "reversed_entry_id": bool(voucher.related) and kind == "credit_note",
        "debit_origin_id": bool(voucher.related) and kind == "debit_note",
    }
    amounts = {
        "vat_untaxed_base_amount": amounts_by_kind["untaxed"],
        "vat_taxable_amount": amounts_by_kind["net"],
        "vat_exempt_base_amount": amounts_by_kind["exempt"],
        "not_vat_taxes_amount": amounts_by_kind["tributes"],
        "vat_amount": amounts_by_kind["vat"],
    }

    def due_payment_date(extra: dict[str, Any]) -> date | None:
        # only asked for services and for MiPyME invoices
        if voucher.concept == 1 and voucher.voucher_type not in FCE_INVOICE_CODES:
            return None
        return voucher.payment_due or invoice_date

    providers: Providers = {
        "batch_count": lambda extra: extra.get("batch_size", 1),
        "document_code": lambda extra: voucher.receiver.doc_type,
        "document_number": lambda extra: voucher.receiver.doc_number,
        "invoice_number": lambda extra: number,
        "amounts": lambda extra: amounts,
        "due_payment_date": due_payment_date,
        "currency_rate": lambda extra: voucher.currency_rate,
        "vat_items": lambda extra: [
            {"Id": i.rate_id, "BaseImp": i.base, "Importe": i.amount} for i in voucher.vat
        ],
        "tributes": lambda extra: [
            {"Id": t.tribute_id, "BaseImp": t.base, "Alic": t.rate, "Importe": t.amount}
            for t in voucher.tributes
        ],
        "related_invoices": lambda extra: [
            {
                "Tipo": r.voucher_type,
                "PtoVta": r.pos,
                "Nro": r.number,
                "Cuit": r.cuit or issuer_cuit,
                "CbteFch": r.voucher_date,
            }
            for r in voucher.related
        ],
        "optionals": lambda extra: optionals(voucher),
    }
    return record, providers


# one numbering at a time per CUIT, point of sale, type and environment
_number_locks: defaultdict[tuple, threading.Lock] = defaultdict(threading.Lock)
_number_locks_guard = threading.Lock()


def _number_lock(*key: Any) -> threading.Lock:
    with _number_locks_guard:
        return _number_locks[key]


def _prepare(
    sessions: SessionService, client: Client, session_id: str, voucher: WsfeVoucher
) -> tuple[dict[str, Any], int]:
    session = sessions.get(client, session_id)
    number = voucher.number
    if number is None:
        last = get_last_voucher(sessions, client, session_id, SERVICE, voucher.pos, voucher.voucher_type)
        number = (last["last_number"] or 0) + 1
    document_type = sessions.registry.document_type(voucher.voucher_type)
    record, providers = adapt(voucher, number, date.today(), document_type, session.cuit)
    mapping = sessions.registry.service(SERVICE).mapping("cae_request")
    return build(mapping, record, {"batch_size": 1}, providers), number


def _plain_totals(voucher: WsfeVoucher) -> dict[str, str]:
    return {key: str(value) for key, value in totals(voucher).items()}


def build_voucher(
    sessions: SessionService, client: Client, session_id: str, voucher: WsfeVoucher
) -> dict[str, Any]:
    """The request that would be sent, without sending it."""
    payload, number = _prepare(sessions, client, session_id, voucher)
    document_type = sessions.registry.document_type(voucher.voucher_type)
    return {
        "number": number,
        "document_type": document_type.name if document_type else None,
        "totals": _plain_totals(voucher),
        "vat": [{"rate_id": i.rate_id, "base": str(i.base), "amount": str(i.amount)} for i in voucher.vat],
        "payload": payload,
    }


def _messages(node: Any, *path: str) -> list[dict[str, Any]]:
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    items = node if isinstance(node, list) else [node] if node else []
    return [{"code": item.get("Code"), "message": item.get("Msg")} for item in items if item]


def authorize_voucher(
    sessions: SessionService, client: Client, session_id: str, voucher: WsfeVoucher
) -> dict[str, Any]:
    """Ask ARCA for the CAE of a voucher."""
    session = sessions.get(client, session_id)
    with _number_lock(session.cuit, session.environment, voucher.pos, voucher.voucher_type):
        payload, number = _prepare(sessions, client, session_id, voucher)
        request = sessions.registry.service(SERVICE).mapping("cae_request")
        answer = to_plain(sessions.call(client, session_id, request, payload).response) or {}

    errors = _messages(answer, "Errors", "Err")
    response_mapping = sessions.registry.service(SERVICE).mapping("cae_response")
    details = read_path(answer, response_mapping.batch_response_path) or []
    if not details:
        raise FiscalWsError(
            "; ".join(f"{e['code']}: {e['message']}" for e in errors) or "Empty answer from ARCA"
        )
    values = build(response_mapping, details[0])
    result = values.get("l10n_ar_fiscal_result")
    due = values.get("l10n_ar_fiscal_auth_code_due")
    return {
        "approved": result == "A",
        "result": result,
        "cae": values.get("l10n_ar_fiscal_auth_code") or None,
        "cae_due": due.isoformat() if due else None,
        "pos": voucher.pos,
        "voucher_type": voucher.voucher_type,
        "number": number,
        "totals": _plain_totals(voucher),
        "observations": _messages(details[0], "Observaciones", "Obs"),
        "errors": errors,
        "events": _messages(answer, "Events", "Evt"),
    }
