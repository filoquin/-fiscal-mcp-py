import base64
import shutil
import subprocess
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

import pytest

from fiscal_mcp.core.errors import FiscalWsError
from fiscal_mcp.core.wsaa import build_tra, parse_ticket, sign_tra

RESPONSE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<loginTicketResponse version="1.0">
  <header>
    <source>CN=wsaahomo, O=AFIP, C=AR, SERIALNUMBER=CUIT 33693450239</source>
    <destination>SERIALNUMBER=CUIT 20111111112, CN=test</destination>
    <uniqueId>123</uniqueId>
    <generationTime>2026-12-03T20:00:00.000-03:00</generationTime>
    <expirationTime>2026-12-04T08:00:00.000-03:00</expirationTime>
  </header>
  <credentials>
    <token>TOKEN</token>
    <sign>SIGN</sign>
  </credentials>
</loginTicketResponse>"""


def test_build_tra():
    now = datetime.fromisoformat("2026-12-03T20:00:00-03:00")
    root = ET.fromstring(build_tra("wsfe", now))
    assert root.tag == "loginTicketRequest"
    assert root.findtext("service") == "wsfe"
    generation = datetime.fromisoformat(root.findtext("header/generationTime"))
    expiration = datetime.fromisoformat(root.findtext("header/expirationTime"))
    assert generation < now < expiration
    assert generation.tzinfo is not None
    assert int(root.findtext("header/uniqueId")) > 0


def test_sign_tra_keeps_the_tra_inside(key_pair):
    cert_pem, key_pem = key_pair
    tra = build_tra("wsfe")
    cms = base64.b64decode(sign_tra(tra, cert_pem, key_pem))
    # LoginCms needs the content attached, not a detached signature
    assert tra in cms


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_sign_tra_verifies_with_openssl(key_pair, tmp_path):
    cert_pem, key_pem = key_pair
    tra = build_tra("wsfe")
    (tmp_path / "cms.der").write_bytes(base64.b64decode(sign_tra(tra, cert_pem, key_pem)))
    (tmp_path / "cert.pem").write_bytes(cert_pem)
    result = subprocess.run(
        ["openssl", "cms", "-verify", "-inform", "DER", "-in", "cms.der", "-CAfile", "cert.pem"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout == tra


def test_parse_ticket():
    ticket = parse_ticket("wsfe", RESPONSE)
    assert (ticket.token, ticket.sign) == ("TOKEN", "SIGN")
    assert ticket.expiration_time - ticket.generation_time == timedelta(hours=12)
    assert ticket.is_valid(ticket.generation_time)
    assert not ticket.is_valid(ticket.expiration_time - timedelta(minutes=1))


def test_parse_ticket_without_credentials():
    with pytest.raises(FiscalWsError, match="credentials/token"):
        parse_ticket("wsfe", "<loginTicketResponse/>")
