"""SOAP access to the ARCA services, with the trace of each call."""

import logging
from dataclasses import dataclass
from typing import Any

from lxml import etree
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context
from zeep import Client, Transport
from zeep.cache import InMemoryCache

from .errors import FiscalWsError

_logger = logging.getLogger(__name__)

# Some *.afip.gov.ar servers use a DH key too small for the default cipher list
ARCA_CIPHERS = "DEFAULT:!DH"
TIMEOUT = 60

# shared so the wsdl of each service is downloaded once per ttl, not once per call
_wsdl_caches: dict[int, InMemoryCache] = {}


class FiscalHTTPAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = create_urllib3_context(ciphers=ARCA_CIPHERS)
        return super().init_poolmanager(*args, **kwargs)


class FiscalTransport(Transport):
    """Transport that keeps the sent and received envelopes of its own calls.

    One transport per client, so the trace belongs to this call only.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.session.mount("https://", FiscalHTTPAdapter())
        self.xml_request: str | None = None
        self.xml_response: str | None = None

    def post(self, address, message, headers):
        try:
            response = super().post(address, message, headers)
        finally:
            self.xml_request = self._pretty(message)
        self.xml_response = self._pretty(response.content)
        return response

    @staticmethod
    def _pretty(content) -> str | None:
        try:
            return etree.tostring(etree.fromstring(content), pretty_print=True).decode("utf-8")
        except Exception:
            return None


@dataclass
class CallResult:
    response: Any
    xml_request: str | None
    xml_response: str | None


def build_client(url: str, wsdl_cache_ttl: int = 300) -> tuple[Client, FiscalTransport]:
    """zeep client for a service url, with the wsdl cache and the trace of its calls."""
    cache = None
    if wsdl_cache_ttl > 0:
        cache = _wsdl_caches.setdefault(wsdl_cache_ttl, InMemoryCache(timeout=wsdl_cache_ttl))
    transport = FiscalTransport(cache=cache, operation_timeout=TIMEOUT, timeout=TIMEOUT)
    try:
        return Client(url, transport=transport), transport
    except Exception as error:
        raise FiscalWsError(f"Could not connect to {url}: {error}") from error


def call_service(client: Client, transport: FiscalTransport, method: str, payload: dict) -> CallResult:
    """Call a method and return its answer along with the exchanged xml."""
    _logger.info("Calling %s", method)
    try:
        response = client.service[method](**payload)
    except Exception as error:
        raise FiscalWsError(str(error)) from error
    return CallResult(response, transport.xml_request, transport.xml_response)
