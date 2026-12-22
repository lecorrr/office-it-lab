"""Loads the company's files into one checked Company."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from officeit.core.company import Company
from officeit.errors import ConfigError

_FILES = {
    "people": "people.yaml",
    "access": "access.yaml",
    "telephony": "telephony.yaml",
    "finance": "finance.yaml",
    "crm": "nethunt.yaml",
}


def load_company(folder: Path) -> Company:
    data = {part: _read(folder / name) for part, name in _FILES.items()}
    try:
        return Company.model_validate(data)
    except ValidationError as error:
        raise ConfigError(f"{folder}: {_explain(error)}") from error


def fingerprint(folder: Path) -> tuple[tuple[int, int], ...]:
    """Changes when any of the company's files does."""
    found = ((folder / name).stat() for name in _FILES.values() if (folder / name).exists())
    return tuple((stat.st_mtime_ns, stat.st_size) for stat in found)


def _read(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from error
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from error


def _explain(error: ValidationError) -> str:
    lines = []
    for item in error.errors(include_url=False):
        part, *rest = (str(step) for step in item["loc"]) if item["loc"] else ("",)
        where = " ".join([_FILES.get(part, part), ".".join(rest)]).strip()
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{where}: {message}" if where else message)
    return "; ".join(lines)
