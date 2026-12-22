"""The same checks against the stand-ins, on every run, and against the real services.

`make live` runs the second half with the keys from .env. It creates one contact, one deal and
one planned income, and deletes them again.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from officeit.core.company import Company
from officeit.fakes.world import EMAIL, FINMAP_KEY, NETHUNT_KEY, World, serving
from officeit.settings import Settings, load_settings
from officeit.wiring import Office

BOTH = [pytest.param("stand-in"), pytest.param("real", marks=pytest.mark.live)]


@pytest.fixture(scope="module", params=BOTH)
def office(
    request: pytest.FixtureRequest, company: Company, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Office]:
    folder: Path = tmp_path_factory.mktemp("contract")
    if request.param == "real":
        settings = load_settings()
        assert "127.0.0.1" not in settings.nethunt_url + settings.finmap_url, (
            "delete OFFICEIT_NETHUNT_URL and OFFICEIT_FINMAP_URL from .env to reach the real ones"
        )
        settings.data_dir = folder
        office = Office(settings, company=company)
        yield office
        office.close()
        return
    world = World(company, lambda: datetime.now(UTC))
    with serving(world.app()) as url:
        settings = Settings(
            _env_file=None,
            data_dir=folder,
            nethunt_email=EMAIL,
            nethunt_api_key=SecretStr(NETHUNT_KEY),
            nethunt_url=f"{url}/nethunt",
            finmap_api_key=SecretStr(FINMAP_KEY),
            finmap_url=f"{url}/finmap",
        )
        office = Office(settings, company=company)
        yield office
        office.close()
