import json
from typing import Annotated

import typer

from .core.errors import FiscalWsError
from .core.registry import Environment, load_registry
from .services.status import service_status
from .settings import Settings

app = typer.Typer(help="ARCA web services, from the command line or as an MCP server.", no_args_is_help=True)


@app.command()
def serve() -> None:
    """Start the MCP server (streamable HTTP)."""
    from .mcp_server import run

    run()


@app.command()
def status(
    service: Annotated[str, typer.Argument(help="Service code, e.g. wsfe")],
    environment: Annotated[Environment, typer.Option("--env")] = Environment.HOMOLOGATION,
) -> None:
    """Check whether a service is up. Needs no certificate."""
    try:
        result = service_status(load_registry(), service, environment, Settings().wsdl_cache_ttl)
    except (KeyError, FiscalWsError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command()
def services() -> None:
    """List the services and their mappings."""
    for code, service in load_registry().services.items():
        typer.echo(f"{code}: {service.name}")
        for mapping in service.mappings.values():
            typer.echo(f"    {mapping.code} → {mapping.method}")


client_app = typer.Typer(help="Clients of the MCP server and what they may use.", no_args_is_help=True)
app.add_typer(client_app, name="client")


def _client_store():
    from .stores.clients import JsonClientStore

    return JsonClientStore(Settings().clients_file)


@client_app.command("add")
def client_add(
    client_id: Annotated[str, typer.Argument(help="Name of the client")],
    cuit: Annotated[list[str], typer.Option(help="CUIT the client may operate; repeatable")],
    secret: Annotated[list[str], typer.Option(help="Secret reference it may use; repeatable")],
) -> None:
    """Create (or replace) a client and print its token. The token is shown only once."""
    from .stores.clients import Client

    token = _client_store().add(Client(id=client_id, cuits=cuit, secrets=secret))
    typer.echo(token)


@client_app.command("list")
def client_list() -> None:
    """List the clients."""
    for client in _client_store().list():
        typer.echo(f"{client.id}: cuits={','.join(client.cuits)} secrets={','.join(client.secrets)}")


@client_app.command("remove")
def client_remove(client_id: str) -> None:
    """Remove a client: its token stops working."""
    if not _client_store().remove(client_id):
        typer.echo(f"Unknown client '{client_id}'", err=True)
        raise typer.Exit(1)
