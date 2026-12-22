from datetime import date
from pathlib import Path

import pytest

from officeit.company import load_company
from officeit.core.company import Company

ROOT = Path(__file__).parents[1]
TODAY = date(2026, 12, 21)  # a Monday: Dmytro has just left, Maksym starts


@pytest.fixture(scope="session")
def company() -> Company:
    return load_company(ROOT / "company")
