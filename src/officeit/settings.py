"""Settings from the environment (OFFICEIT_*) or a .env file."""

from pathlib import Path

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from officeit.adapters import finmap, google, nethunt, telegram
from officeit.errors import ConfigError

_NOT_SET = SecretStr("")


class Settings(BaseSettings):
    # An empty line in .env means the default: for an address, the service itself.
    model_config = SettingsConfigDict(
        env_prefix="OFFICEIT_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    company_dir: Path = Path("company")
    data_dir: Path = Path("var")
    public_url: str = "http://127.0.0.1:8830"
    # Part of the webhooks' addresses, and what signs the links to recordings.
    hook_token: SecretStr = _NOT_SET
    lead_token: SecretStr = _NOT_SET  # what the website sends along with a lead, checked by n8n

    nethunt_api_key: SecretStr = _NOT_SET  # a token of the API v2, nh_live_...
    nethunt_url: str = nethunt.BASE_URL
    nethunt_weekly_calls: int = Field(default=20_000, ge=0)  # 0: the plan has no limit
    nethunt_poll_min: int = Field(default=5, ge=0)  # 0: only the workflows tell what changed

    finmap_api_key: SecretStr = _NOT_SET
    finmap_url: str = finmap.BASE_URL
    finmap_poll_min: int = Field(default=5, ge=0)  # 0: only its webhook and the daily check

    google_key_file: Path | None = None
    google_admin: str = ""
    google_token: SecretStr = _NOT_SET  # a ready token instead of a key file, for the test double
    google_url: str = google.BASE_URL

    telegram_bot_token: SecretStr = _NOT_SET
    telegram_chat_id: str = ""
    telegram_url: str = telegram.BASE_URL

    # The help desk. Without an address there is none, and the administrator's tasks stay in
    # `officeit tasks`.
    glpi_url: str = ""
    glpi_login: str = "officeit"
    glpi_password: SecretStr = _NOT_SET
    glpi_agent_password: SecretStr = _NOT_SET  # what the computers report with
    # The model that gives requests their topic. Without an address their words do.
    ollama_url: str = ""
    ollama_model: str = "gemma4:12b"

    pbx_url: str = "http://127.0.0.1:8832"
    pbx_password: SecretStr = _NOT_SET
    pbx_office_dir: Path = Path("var/pbx/office")
    pbx_spool_dir: Path = Path("var/pbx/calls")
    pbx_recordings_dir: Path = Path("var/pbx/recordings")
    pbx_route_url: str = "http://127.0.0.1:8830/pbx/route"
    # Where the PBX listens for phones, and where the provider's line comes from. The second
    # default is the stand-in provider: another loopback address, so the PBX can tell it apart.
    sip_host: str = "127.0.0.1"
    sip_port: int = 5060
    trunk_host: str = "127.0.0.2"
    trunk_port: int = 5060
    trunk_username: str = ""
    trunk_password: SecretStr = _NOT_SET

    def secret(self, name: str) -> str:
        """A secret that the current command cannot do without."""
        value = getattr(self, name)
        if not isinstance(value, SecretStr) or not value.get_secret_value():
            raise ConfigError(f"OFFICEIT_{name.upper()} is not set")
        return value.get_secret_value()


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        problems = "; ".join(
            f"OFFICEIT_{str(item['loc'][0]).upper()}: {item['msg']}" for item in error.errors()
        )
        raise ConfigError(problems) from error
