from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from fiscal_mcp.core.conditions import ConditionError, evaluate, matches_domain
from fiscal_mcp.core.mapping import build
from fiscal_mcp.core.registry import load_registry
from fiscal_mcp.services.wsfe_voucher import VatItem, WsfeVoucher, adapt, totals

ISSUER = "30111111118"

TODAY = date(2026, 12, 3)
CONSUMER = {"doc_type": 99, "doc_number": "0", "vat_condition": 5}


def payload(**fields):
    voucher = WsfeVoucher(**fields)
    registry = load_registry()
    record, providers = adapt(voucher, 4670, TODAY, registry.document_type(voucher.voucher_type), ISSUER)
    mapping = registry.service("wsfe").mapping("cae_request")
    return build(mapping, record, {"batch_size": 1}, providers)["FeCAEReq"]


def test_factura_b_consumidor_final():
    request = payload(
        pos=1, voucher_type=6, concept=1, receiver=CONSUMER, vat=[{"rate_id": 5, "base": 100, "amount": 21}]
    )
    assert request["FeCabReq"] == {"CantReg": 1, "PtoVta": 1, "CbteTipo": 6}
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail == {
        "Concepto": 1,
        "DocTipo": 99,
        "DocNro": 0,
        "CbteDesde": 4670,
        "CbteHasta": 4670,
        "CbteFch": "20261203",
        "ImpTotal": "121.00",
        "ImpTotConc": "0.00",
        "ImpNeto": "100.00",
        "ImpOpEx": "0.00",
        "ImpTrib": "0.00",
        "ImpIVA": "21.00",
        "MonId": "PES",
        "MonCotiz": "1.000000",
        "CondicionIVAReceptorId": 5,
        "Iva": {"AlicIva": [{"Id": 5, "BaseImp": "100.00", "Importe": "21.00"}]},
    }


def test_factura_c_has_no_vat():
    request = payload(
        pos=2,
        voucher_type=11,
        concept=1,
        receiver={"doc_type": 80, "doc_number": "30111111118", "vat_condition": 1},
        net=Decimal("250.50"),
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["ImpNeto"] == "250.50"
    assert detail["ImpTotal"] == "250.50"
    assert detail["ImpIVA"] == "0.00"
    assert "Iva" not in detail


def test_services_carry_their_dates():
    request = payload(
        pos=1,
        voucher_type=1,
        concept=2,
        receiver={"doc_type": 80, "doc_number": "30111111118", "vat_condition": 1},
        vat=[{"rate_id": 4, "base": 1000, "amount": 105}],
        service_from=date(2026, 11, 1),
        service_to=date(2026, 11, 30),
        payment_due=date(2026, 12, 15),
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert (detail["FchServDesde"], detail["FchServHasta"], detail["FchVtoPago"]) == (
        "20261101",
        "20261130",
        "20261215",
    )


def test_credit_note_with_related_voucher():
    request = payload(
        pos=1,
        voucher_type=8,
        concept=1,
        receiver=CONSUMER,
        vat=[{"rate_id": 5, "base": 100, "amount": 21}],
        related=[{"voucher_type": 6, "pos": 1, "number": 3770, "cuit": "30111111118"}],
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["CbtesAsoc"] == {"CbteAsoc": [{"Tipo": 6, "PtoVta": 1, "Nro": 3770, "Cuit": "30111111118"}]}
    assert "PeriodoAsoc" not in detail


def test_credit_note_with_period():
    request = payload(
        pos=1,
        voucher_type=8,
        concept=1,
        receiver=CONSUMER,
        vat=[{"rate_id": 5, "base": 100, "amount": 21}],
        period_from=date(2026, 11, 1),
        period_to=date(2026, 11, 30),
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["PeriodoAsoc"] == {"FchDesde": "20261101", "FchHasta": "20261130"}


def test_foreign_currency():
    request = payload(
        pos=1,
        voucher_type=1,
        concept=1,
        receiver={"doc_type": 80, "doc_number": "30111111118", "vat_condition": 1},
        vat=[{"rate_id": 5, "base": 100, "amount": 21}],
        currency="DOL",
        currency_rate=Decimal("1050.5"),
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert (detail["MonId"], detail["MonCotiz"], detail["CanMisMonExt"]) == ("DOL", "1050.500000", "N")


def test_credit_note_related_defaults_to_issuer_cuit():
    request = payload(
        pos=1,
        voucher_type=3,
        concept=1,
        receiver={"doc_type": 80, "doc_number": "20313932975", "vat_condition": 1},
        vat=[{"rate_id": 5, "base": 100, "amount": 21}],
        related=[{"voucher_type": 1, "pos": 1, "number": 10}],
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["CbtesAsoc"]["CbteAsoc"][0]["Cuit"] == ISSUER


def test_receipt_is_accepted():
    request = payload(
        pos=1, voucher_type=4, concept=1, receiver=CONSUMER, vat=[{"rate_id": 5, "base": 10, "amount": 2.1}]
    )
    assert request["FeCabReq"]["CbteTipo"] == 4


def test_fce_invoice_carries_due_date_and_optionals():
    request = payload(
        pos=1,
        voucher_type=201,
        concept=1,
        receiver={"doc_type": 80, "doc_number": "20313932975", "vat_condition": 1},
        vat=[{"rate_id": 5, "base": 1000000, "amount": 210000}],
        fce_transmission="SCA",
        cbu="0110599520000001234567",
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["FchVtoPago"] == "20261203"
    assert detail["Opcionales"] == {
        "Opcional": [{"Id": 27, "Valor": "SCA"}, {"Id": 2101, "Valor": "0110599520000001234567"}]
    }


def test_fce_credit_note_cancellation():
    request = payload(
        pos=1,
        voucher_type=203,
        concept=1,
        receiver={"doc_type": 80, "doc_number": "20313932975", "vat_condition": 1},
        vat=[{"rate_id": 5, "base": 100, "amount": 21}],
        related=[{"voucher_type": 201, "pos": 1, "number": 5}],
        fce_cancellation=True,
    )
    (detail,) = request["FeDetReq"]["FECAEDetRequest"]
    assert detail["Opcionales"] == {"Opcional": [{"Id": 22, "Valor": "S"}]}


@pytest.mark.parametrize(
    "fields",
    [
        {"voucher_type": 6, "vat": [{"rate_id": 5, "base": 100, "amount": 20}]},
        {"voucher_type": 11, "vat": [{"rate_id": 5, "base": 100, "amount": 21}]},
        {"voucher_type": 6, "net": 100},
        {"voucher_type": 999, "net": 100},
        {"voucher_type": 6, "concept": 2, "vat": [{"rate_id": 5, "base": 100, "amount": 21}]},
    ],
)
def test_business_rules_are_left_to_the_guide_and_arca(fields):
    # wrong for ARCA, but well formed: the server builds it and ARCA answers
    payload(**{"pos": 1, "concept": 1, "receiver": CONSUMER, **fields})


@pytest.mark.parametrize(
    "fields",
    [
        {"pos": 0},
        {"concept": 4},
        {"receiver": {"doc_type": 80, "doc_number": "30-11111111-8", "vat_condition": 1}},
        {"cbu": "123"},
        {"fce_transmission": "XXX"},
    ],
)
def test_malformed_vouchers(fields):
    with pytest.raises(ValidationError):
        WsfeVoucher(**{"pos": 1, "voucher_type": 6, "concept": 1, "receiver": CONSUMER, **fields})


def test_conditions():
    record = {"currency_id": {"code": "DOL"}, "flag": "S", "day": date(2026, 12, 4)}
    names = {"record": record, "today": TODAY, "extra": {}}
    assert evaluate("record.currency_id.code != 'PES' and record.flag == 'S'", names) is True
    assert evaluate("not (record.day > today)", names) is False
    assert evaluate("bool(record.missing)", names) is False
    assert matches_domain(record, "[('currency_id.code', 'in', ['DOL', 'EUR'])]")
    assert not matches_domain(record, "[('flag', '!=', 'S')]")


@pytest.mark.parametrize(
    "expression",
    ["__import__('os')", "record.__class__", "open('x')", "(lambda: 1)()", "[x for x in record]"],
)
def test_conditions_refuse_code(expression):
    with pytest.raises(ConditionError):
        evaluate(expression, {"record": {}})


@pytest.mark.parametrize(
    ("item", "base", "amount"),
    [
        ({"rate_id": 5, "gross": 121}, "100.00", "21.00"),
        ({"rate_id": 5, "gross": 1000}, "826.45", "173.55"),
        ({"rate_id": 4, "gross": "55.25"}, "50.00", "5.25"),
        ({"rate_id": 5, "base": "826.45"}, "826.45", "173.55"),
        ({"rate_id": 3, "gross": 80}, "80.00", "0.00"),
        ({"rate_id": 5, "base": 100, "amount": 20}, "100", "20"),
    ],
)
def test_vat_is_computed(item, base, amount):
    vat = VatItem(**item)
    assert (str(vat.base), str(vat.amount)) == (base, amount)


def test_gross_keeps_the_total():
    voucher = WsfeVoucher(
        pos=1, voucher_type=6, concept=1, receiver=CONSUMER, vat=[{"rate_id": 5, "gross": 1000}]
    )
    assert totals(voucher)["total"] == Decimal("1000.00")


@pytest.mark.parametrize(
    "item",
    [
        {"rate_id": 5},
        {"rate_id": 5, "base": 100, "gross": 121},
        {"rate_id": 5, "gross": 121, "amount": 21},
        {"rate_id": 99, "base": 100},
    ],
)
def test_vat_item_needs_one_amount(item):
    with pytest.raises(ValidationError):
        VatItem(**item)
