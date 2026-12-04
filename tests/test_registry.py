import pytest

from fiscal_mcp.core.registry import Environment, load_registry


def test_services_and_mappings_load():
    registry = load_registry()
    assert set(registry.services) == {"LoginCms", "ws_sr_padron_a5", "wsfecred", "wsfe", "wsfex", "wsbfe"}
    cae = registry.service("wsfe").mapping("cae_request")
    assert cae.method == "FECAESolicitar"
    assert cae.batch_limit == 250
    assert cae.lines[0]["name"] == "FeCAEReq"


def test_url_depends_on_environment():
    wsfe = load_registry().service("wsfe")
    assert "wswhomo" in wsfe.url(Environment.HOMOLOGATION)
    assert "servicios1" in wsfe.url(Environment.PRODUCTION)


def test_services_with_dummy():
    assert load_registry().with_dummy() == ["ws_sr_padron_a5", "wsbfe", "wsfe", "wsfecred", "wsfex"]


def test_unknown_service_and_mapping():
    registry = load_registry()
    with pytest.raises(KeyError, match="Unknown service"):
        registry.service("nope")
    with pytest.raises(KeyError, match="no 'nope' mapping"):
        registry.service("wsfe").mapping("nope")


def test_local_mappings_are_loaded():
    wsfe = load_registry().service("wsfe")
    assert wsfe.mapping("receiver_vat_conditions").method == "FEParamGetCondicionIvaReceptor"
    assert wsfe.mapping("cae_request").method == "FECAESolicitar"
