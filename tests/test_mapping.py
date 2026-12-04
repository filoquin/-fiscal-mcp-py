from datetime import date

import pytest

from fiscal_mcp.core.errors import FiscalWsError
from fiscal_mcp.core.mapping import build, format_value, read_path
from fiscal_mcp.core.registry import load_registry
from fiscal_mcp.services.vouchers import raise_service_errors


def test_read_path():
    answer = {"FeDetResp": {"FECAEDetResponse": [{"CAE": "123"}]}}
    assert read_path(answer, "FeDetResp.FECAEDetResponse[0].CAE") == "123"
    assert read_path(answer, "FeDetResp.Missing.CAE") is None


@pytest.mark.parametrize(
    ("fmt", "value", "expected"),
    [
        ("int", "7", 7),
        ("float2", 10, "10.00"),
        ("float6", 1.5, "1.500000"),
        ("date", date(2026, 12, 3), "20261203"),
        ("date_in", "20261203", date(2026, 12, 3)),
        ("bool_sn", True, "S"),
        ("bool_sn", None, "N"),
        ("str", None, None),
    ],
)
def test_format_value(fmt, value, expected):
    assert format_value(fmt, value) == expected


def test_build_last_invoice_per_service():
    registry = load_registry()
    source, extra = {"l10n_ar_afip_pos_number": 3}, {"document_type_code": 19}
    assert build(registry.service("wsfe").mapping("last_invoice"), source, extra) == {
        "PtoVta": 3,
        "CbteTipo": 19,
    }
    assert build(registry.service("wsfex").mapping("last_invoice"), source, extra) == {
        "Cbte_Tipo": 19,
        "Pto_venta": 3,
    }
    response = {"FEXResult_LastCMP": {"Cbte_nro": 41}}
    assert build(registry.service("wsfex").mapping("last_invoice_response"), response) == {"number": 41}


def test_service_errors():
    raise_service_errors("wsfe", {"Errors": None})
    raise_service_errors("wsfex", {"FEXErr": {"ErrCode": 0, "ErrMsg": "OK"}})
    with pytest.raises(FiscalWsError, match="10015: bad pos"):
        raise_service_errors("wsfe", {"Errors": {"Err": [{"Code": 10015, "Msg": "bad pos"}]}})


def test_get_voucher_uses_the_input_names(monkeypatch):
    from datetime import date as day

    from fiscal_mcp.services import vouchers

    answer = {
        "ResultGet": {
            "CbteDesde": 3807, "CbteTipo": 6, "CbteFch": "20261203", "Resultado": "A", "EmisionTipo": "CAE",
            "CodAutorizacion": "86491142087006", "FchVto": "20261213", "DocTipo": 99, "DocNro": 0,
            "ImpTotal": 121.0, "ImpNeto": 100.0, "ImpTotConc": 5.0, "ImpOpEx": 0.0, "ImpTrib": 0.0,
            "ImpIVA": 21.0, "MonId": "PES", "MonCotiz": 1.0, "Concepto": 1,
            "Iva": {"AlicIva": [{"Id": 5, "BaseImp": 100.0, "Importe": 21.0}]},
        },
        "Errors": None,
    }  # fmt: skip

    class FakeSessions:
        registry = load_registry()

        def call(self, client, session_id, mapping, payload):
            assert payload == {"FeCompConsReq": {"PtoVta": 1, "CbteTipo": 6, "CbteNro": 3807}}
            return type("Result", (), {"response": answer})()

    result = vouchers.get_voucher(FakeSessions(), None, "s", 1, 6, 3807)
    assert result["voucher_type"] == 6
    assert result["issue_date"] == day(2026, 12, 3).isoformat()
    assert result["cae"] == "86491142087006"
    assert result["totals"]["net"] == 100.0
    assert result["totals"]["untaxed"] == 5.0
    assert result["vat"] == [{"rate_id": 5, "base": 100.0, "amount": 21.0}]
