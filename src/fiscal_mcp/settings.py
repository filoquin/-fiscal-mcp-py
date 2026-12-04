from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Server settings, read from FISCAL_MCP_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="FISCAL_MCP_")

    data_dir: Path = Path.home() / ".local" / "share" / "fiscal-mcp"
    host: str = "127.0.0.1"
    port: int = 8000
    wsdl_cache_ttl: int = 300

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def sessions_db(self) -> Path:
        return self.data_dir / "sessions.db"

    @property
    def clients_file(self) -> Path:
        return self.data_dir / "clients.json"

    @property
    def public_url(self) -> str:
        return f"http://{self.host}:{self.port}"
