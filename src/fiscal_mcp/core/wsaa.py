"""WSAA: access tickets for the other services.

The TRA (access ticket request) is signed with the private key of the
certificate. Signing and calling LoginCms are separate steps, so the signature
can be made where the key lives: in the CLI of a local client, or in the server
with a key read from a secret store.
"""

import base64
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7
from defusedxml.ElementTree import fromstring as safe_fromstring

from .errors import FiscalWsError
from .registry import WSAA_CODE, Environment, Registry
from .transport import build_client, call_service

# the generation time goes back a bit, so a server clock slightly ahead is not rejected
CLOCK_SKEW = timedelta(minutes=2)
TRA_TTL = timedelta(minutes=10)
RENEW_MARGIN = timedelta(minutes=5)


@dataclass(frozen=True)
class Ticket:
    service: str
    token: str
    sign: str
    generation_time: datetime
    expiration_time: datetime

    def is_valid(self, now: datetime | None = None) -> bool:
        now = now or datetime.now().astimezone()
        return now + RENEW_MARGIN < self.expiration_time


def build_tra(service: str, now: datetime | None = None) -> bytes:
    """Access ticket request for a service, as the XML that gets signed."""
    now = (now or datetime.now()).astimezone().replace(microsecond=0)
    root = ET.Element("loginTicketRequest", version="1.0")
    header = ET.SubElement(root, "header")
    ET.SubElement(header, "uniqueId").text = str(int(time.time()))
    ET.SubElement(header, "generationTime").text = (now - CLOCK_SKEW).isoformat()
    ET.SubElement(header, "expirationTime").text = (now + TRA_TTL).isoformat()
    ET.SubElement(root, "service").text = service
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def sign_tra(tra: bytes, cert_pem: bytes, key_pem: bytes, password: bytes | None = None) -> str:
    """CMS with the TRA inside, signed with the key, in base64 as LoginCms takes it."""
    certificate = x509.load_pem_x509_certificate(cert_pem)
    key = serialization.load_pem_private_key(key_pem, password=password)
    cms = (
        pkcs7.PKCS7SignatureBuilder()
        .set_data(tra)
        .add_signer(certificate, key, hashes.SHA256())  # type: ignore[arg-type]
        # Binary: sign the bytes as they are, without turning \n into \r\n
        .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary])
    )
    return base64.b64encode(cms).decode("ascii")


def parse_ticket(service: str, response_xml: str) -> Ticket:
    root = safe_fromstring(response_xml)

    def text(path: str) -> str:
        value = root.findtext(path)
        if not value:
            raise FiscalWsError(f"The WSAA answer has no {path}")
        return value

    return Ticket(
        service=service,
        token=text("credentials/token"),
        sign=text("credentials/sign"),
        generation_time=datetime.fromisoformat(text("header/generationTime")),
        expiration_time=datetime.fromisoformat(text("header/expirationTime")),
    )


def login(
    registry: Registry,
    environment: Environment,
    service: str,
    cms: str,
    wsdl_cache_ttl: int = 300,
) -> Ticket:
    """Exchange a signed TRA for an access ticket."""
    registry.service(service)  # fail before calling WSAA on an unknown service
    url = registry.service(WSAA_CODE).url(environment)
    client, transport = build_client(url, wsdl_cache_ttl)
    result = call_service(client, transport, "loginCms", {"in0": cms})
    return parse_ticket(service, result.response)
