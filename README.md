# fiscal-mcp

Servidor MCP y CLI para los web services de ARCA (ex AFIP): autenticación WSAA, padrón, factura electrónica (WSFEv1, WSFEX, WSBFE) y factura de crédito (WSFECRED).

Estado: en desarrollo. Hoy responde el estado de los servicios; el login y las consultas con sesión vienen después.

## Uso

Requiere [uv](https://docs.astral.sh/uv/).

```
uv run fiscal-mcp services            # servicios y mappings
uv run fiscal-mcp status wsfe         # estado de un servicio (homologación)
uv run fiscal-mcp status wsfe --env production
uv run fiscal-mcp serve               # server MCP en http://127.0.0.1:8000/mcp
```

Configuración por variables de entorno:

| Variable | Por defecto |
|---|---|
| `FISCAL_MCP_DATA_DIR` | `~/.local/share/fiscal-mcp` |
| `FISCAL_MCP_HOST` | `127.0.0.1` |
| `FISCAL_MCP_PORT` | `8000` |
| `FISCAL_MCP_WSDL_CACHE_TTL` | `300` (segundos) |

## Tools MCP

| Tool | Qué hace |
|---|---|
| `service_status` | consulta el método dummy de un servicio; no pide sesión ni certificado |

Hay una tool por método de ARCA, con prefijo de servicio (`wsfe_…`, `padron_…`), más `login`, `list_sessions`, `session_info` y `logout`. El cliente MCP las lista con su descripción.

## Skill

[skills/facturar-arca/SKILL.md](skills/facturar-arca/SKILL.md) guía al modelo para emitir y consultar comprobantes con estas tools: conexión, qué comprobante corresponde, cómo armar los importes, confirmación antes de autorizar y consulta de a un comprobante. Se instala copiando la carpeta en `.claude/skills/` (Claude Code) o en el lugar de skills de cada cliente.

## Desarrollo

```
uv run ruff check src tests
uv run pytest              # sin red
uv run pytest -m live      # contra los servicios de homologación de ARCA
```

Los servicios y mappings están en [`src/fiscal_mcp/contract/`](src/fiscal_mcp/contract/README.md).

## Origen

La conexión y el mapeo declarativo vienen del módulo [`l10n_ar_fiscal_ws`](https://github.com/ingadhoc/odoo-argentina-ce/tree/20.0/l10n_ar_fiscal_ws) de Odoo Community.

## Licencia

AGPL-3.0-or-later.
