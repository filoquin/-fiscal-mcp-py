from collections.abc import Callable
from enum import StrEnum
from functools import wraps
from typing import Annotated, Any, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .auth import ClientTokenVerifier
from .core.errors import AccessDenied, FiscalWsError, SecretError, SessionError
from .core.registry import WSAA_CODE, Environment, load_registry
from .services import wsfe_voucher
from .services.sessions import SessionService
from .services.status import service_status as check_service
from .services.taxpayer import get_taxpayer as fetch_taxpayer
from .services.vouchers import get_document_types as fetch_document_types
from .services.vouchers import get_last_voucher as fetch_last_voucher
from .services.vouchers import get_param_table
from .services.vouchers import get_points_of_sale as fetch_points_of_sale
from .services.vouchers import get_voucher as fetch_voucher
from .services.wsfe_voucher import WsfeVoucher
from .settings import Settings
from .stores.clients import Client, JsonClientStore
from .stores.secrets import LocalFileSecretStore, SecretResolver
from .stores.sessions import SqliteSessionStore

settings = Settings()
registry = load_registry()
clients = JsonClientStore(settings.clients_file)
sessions = SessionService(
    registry,
    SqliteSessionStore(settings.sessions_db),
    SecretResolver(LocalFileSecretStore(settings.secrets_dir)),
    settings.wsdl_cache_ttl,
)

server = MCPServer(
    name="fiscal-mcp",
    instructions="Web services de ARCA. Primero se abre una sesión con `login` (ahí se fija el "
    "entorno: homologación o producción) y después se pasa su session_id a las demás tools.",
    token_verifier=ClientTokenVerifier(clients),
    auth=AuthSettings(
        issuer_url=settings.public_url,
        resource_server_url=f"{settings.public_url}/mcp",
    ),
)

# enums, so the schema lists the valid codes and the client rejects any other
DummyService = StrEnum("DummyService", {code: code for code in registry.with_dummy()})
LoginService = StrEnum("LoginService", {code: code for code in registry.services if code != WSAA_CODE})
SessionId = Annotated[str, Field(description="session_id que devolvió login")]
Cuit = Annotated[str, Field(pattern=r"^\d{11}$", description="CUIT de 11 dígitos, sin guiones")]

EXPECTED_ERRORS = (FiscalWsError, SessionError, SecretError, AccessDenied, ValueError, KeyError)


def current_client() -> Client:
    token = get_access_token()
    client = clients.get(token.client_id) if token else None
    if client is None:
        raise ToolError("Unknown client")
    return client


def tool_errors(func: Callable) -> Callable:
    """Expected failures reach the client with their message; anything else stays generic."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except EXPECTED_ERRORS as error:
            raise ToolError(str(error)) from error

    return wrapper


READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


@server.tool(title="Estado de un web service de ARCA", annotations=READ_ONLY)
@tool_errors
def service_status(
    service: DummyService,
    environment: Environment = Environment.HOMOLOGATION,
) -> dict[str, Any]:
    """Consulta si un web service de ARCA está funcionando. No pide sesión ni certificado."""
    return check_service(registry, service.value, environment, settings.wsdl_cache_ttl)


@server.tool(
    title="Abrir una sesión en ARCA",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True),
)
@tool_errors
def login(
    cuit: Cuit,
    services: Annotated[
        list[LoginService],
        Field(min_length=1, description="Servicios a usar en la sesión, por ejemplo [wsfe, ws_sr_padron_a5]"),
    ],
    secret_ref: Annotated[
        str | None,
        Field(
            description="Dónde está el certificado, por ejemplo local:demo. "
            "Si el cliente tiene uno solo, se omite"
        ),
    ] = None,
    environment: Environment = Environment.HOMOLOGATION,
) -> dict[str, Any]:
    """Abre una sesión para un CUIT y pide un ticket de acceso para cada servicio.

    El entorno queda fijo para toda la sesión. Hay una sesión por CUIT y entorno: si ya existe,
    devuelve la misma y le suma los servicios pedidos. Si hay un ticket vigente del mismo
    certificado, se reusa en vez de pedir otro. Si falta secret_ref y el cliente tiene más de un certificado,
    hay que preguntarle a la persona dónde está el suyo.
    """
    return sessions.login(current_client(), cuit, environment, [s.value for s in services], secret_ref)


@server.tool(title="Estado de una sesión", annotations=READ_ONLY)
@tool_errors
def session_info(session_id: SessionId) -> dict[str, Any]:
    """CUIT, entorno y servicios de una sesión, con el vencimiento de cada ticket."""
    return sessions.info(current_client(), session_id)


@server.tool(title="Sesiones abiertas", annotations=READ_ONLY)
@tool_errors
def list_sessions(cuit: Cuit, environment: Environment = Environment.HOMOLOGATION) -> dict[str, Any]:
    """Sesiones abiertas de un CUIT en un entorno, con los servicios que tienen ticket vigente.

    Sirve para saber si ya hay conexión antes de hacer login. Solo responde por el CUIT que se
    pregunta: no lista los demás.
    """
    return {"sessions": sessions.find(current_client(), cuit, environment)}


@server.tool(
    title="Cerrar una sesión",
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
)
@tool_errors
def logout(session_id: SessionId) -> dict[str, Any]:
    """Cierra una sesión en este server. En ARCA sus tickets siguen vigentes hasta que vencen."""
    sessions.logout(current_client(), session_id)
    return {"session_id": session_id, "closed": True}


@server.tool(title="Datos de un contribuyente (padrón A5)", annotations=READ_ONLY)
@tool_errors
def padron_get_taxpayer(session_id: SessionId, cuit: Cuit) -> dict[str, Any]:
    """Datos del padrón de un contribuyente: razón social, domicilio, condición fiscal.

    Pide una sesión con ws_sr_padron_a5.
    """
    return fetch_taxpayer(sessions, current_client(), session_id, cuit)


@server.tool(title="WSFE: último comprobante autorizado", annotations=READ_ONLY)
@tool_errors
def wsfe_get_last_voucher(
    session_id: SessionId,
    pos: Annotated[int, Field(ge=1, description="Número de punto de venta")],
    voucher_type: Annotated[
        int,
        Field(
            ge=1, description="Código ARCA del tipo de comprobante: 1 Factura A, 6 Factura B, 11 Factura C"
        ),
    ],
) -> dict[str, Any]:
    """Número del último comprobante que ARCA autorizó para un punto de venta y tipo de comprobante."""
    return fetch_last_voucher(sessions, current_client(), session_id, "wsfe", pos, voucher_type)


@server.tool(title="WSFE: puntos de venta habilitados", annotations=READ_ONLY)
@tool_errors
def wsfe_get_points_of_sale(session_id: SessionId) -> dict[str, Any]:
    """Puntos de venta habilitados en ARCA para factura electrónica (wsfe), con su estado.

    Pide una sesión con wsfe.
    """
    return fetch_points_of_sale(sessions, current_client(), session_id)


@server.tool(title="WSFE: tipos de documento del receptor", annotations=READ_ONLY)
@tool_errors
def wsfe_get_document_types(session_id: SessionId) -> dict[str, Any]:
    """Tipos de documento del receptor que acepta ARCA (80 CUIT, 86 CUIL, 96 DNI, 99 sin identificar…).

    Es el doc_type que se manda en el receptor de wsfe_authorize_voucher. Pide una sesión con wsfe.
    """
    return fetch_document_types(sessions, current_client(), session_id)


@server.tool(title="WSFE: tipos de comprobante", annotations=READ_ONLY)
@tool_errors
def wsfe_get_voucher_types(session_id: SessionId) -> dict[str, Any]:
    """Tipos de comprobante de ARCA (1 Factura A, 6 Factura B, 11 Factura C, 3 nota de crédito A…).

    Es el voucher_type de las demás tools de wsfe. Pide una sesión con wsfe.
    """
    return {"voucher_types": get_param_table(sessions, current_client(), session_id, "voucher_types")}


@server.tool(title="WSFE: alícuotas de IVA", annotations=READ_ONLY)
@tool_errors
def wsfe_get_vat_rates(session_id: SessionId) -> dict[str, Any]:
    """Alícuotas de IVA de ARCA (3 = 0%, 4 = 10,5%, 5 = 21%…). Es el rate_id del IVA de un comprobante.

    Pide una sesión con wsfe.
    """
    return {"vat_rates": get_param_table(sessions, current_client(), session_id, "vat_rates")}


@server.tool(title="WSFE: monedas", annotations=READ_ONLY)
@tool_errors
def wsfe_get_currencies(session_id: SessionId) -> dict[str, Any]:
    """Monedas de ARCA con su código (PES, DOL, 060…). Es el currency de un comprobante.

    Pide una sesión con wsfe.
    """
    return {"currencies": get_param_table(sessions, current_client(), session_id, "currencies")}


@server.tool(title="WSFE: tipos de tributo", annotations=READ_ONLY)
@tool_errors
def wsfe_get_tribute_types(session_id: SessionId) -> dict[str, Any]:
    """Tipos de tributo de ARCA (percepciones, impuestos internos…). Es el tribute_id de un comprobante.

    Pide una sesión con wsfe.
    """
    return {"tribute_types": get_param_table(sessions, current_client(), session_id, "tribute_types")}


@server.tool(title="WSFE: condiciones frente al IVA del receptor", annotations=READ_ONLY)
@tool_errors
def wsfe_get_receiver_vat_conditions(
    session_id: SessionId,
    voucher_class: Annotated[
        Literal["A", "B", "C", "M"] | None,
        Field(description="Letra del comprobante, para ver solo las condiciones válidas para ella"),
    ] = None,
) -> dict[str, Any]:
    """Condiciones frente al IVA del receptor (1 responsable inscripto, 5 consumidor final, 6 monotributo…).

    Es el vat_condition del receptor de un comprobante. Para saber si una condición sirve para una
    letra, consultar con voucher_class: la columna de letras de la tabla sin filtrar no es completa.
    Pide una sesión con wsfe.
    """
    extra = {"voucher_class": voucher_class} if voucher_class else {}
    rows = get_param_table(sessions, current_client(), session_id, "receiver_vat_conditions", extra)
    return {"receiver_vat_conditions": rows}


@server.tool(title="WSFE: consultar un comprobante emitido", annotations=READ_ONLY)
@tool_errors
def wsfe_get_voucher(
    session_id: SessionId,
    pos: Annotated[int, Field(ge=1, description="Número de punto de venta")],
    voucher_type: Annotated[
        int,
        Field(
            ge=1, description="Código ARCA del tipo de comprobante: 1 Factura A, 6 Factura B, 11 Factura C"
        ),
    ],
    number: Annotated[int, Field(ge=1, description="Número del comprobante")],
) -> dict[str, Any]:
    """Comprobante tal como lo tiene ARCA: resultado, CAE y vencimiento, receptor, fecha e importes.

    Sirve para confirmar que un comprobante quedó autorizado. Pide una sesión con wsfe.
    """
    return fetch_voucher(sessions, current_client(), session_id, pos, voucher_type, number)


@server.tool(title="WSFE: armar un comprobante sin enviarlo", annotations=READ_ONLY)
@tool_errors
def wsfe_build_voucher(session_id: SessionId, voucher: WsfeVoucher) -> dict[str, Any]:
    """Arma el pedido de CAE de un comprobante y lo devuelve sin mandarlo a ARCA, para revisarlo.

    Si no se da el número, consulta el último autorizado y usa el siguiente. Pide una sesión con wsfe.
    """
    return wsfe_voucher.build_voucher(sessions, current_client(), session_id, voucher)


@server.tool(
    title="WSFE: pedir el CAE de un comprobante",
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
    ),
)
@tool_errors
def wsfe_authorize_voucher(session_id: SessionId, voucher: WsfeVoucher) -> dict[str, Any]:
    """Pide a ARCA el CAE de un comprobante (factura, nota de débito o de crédito) sin detalle.

    Un comprobante autorizado no se puede anular: se corrige con una nota de crédito. En producción
    tiene efecto fiscal. Conviene revisarlo antes con wsfe_build_voucher. El server solo controla la
    forma de los datos: qué comprobante corresponde y si los importes cierran lo decide quien
    factura, y ARCA rechaza lo que no cumple. Si no se da el número, se
    usa el último autorizado + 1. Devuelve el resultado (A aprobado, R rechazado), el CAE, su
    vencimiento y las observaciones de ARCA. Pide una sesión con wsfe.
    """
    return wsfe_voucher.authorize_voucher(sessions, current_client(), session_id, voucher)


def run() -> None:
    server.run("streamable-http", host=settings.host, port=settings.port)
