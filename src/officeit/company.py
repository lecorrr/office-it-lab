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
    "support": "support.yaml",
    "workstations": "workstations.yaml",
}
_ARTICLES = "articles"


def load_company(folder: Path) -> Company:
    data = {part: read_yaml(folder / name) for part, name in _FILES.items()}
    data["articles"] = {path.stem: _article(path) for path in _article_files(folder)}
    try:
        return Company.model_validate(data)
    except ValidationError as error:
        raise ConfigError(f"{folder}: {_explain(error)}") from error


def fingerprint(folder: Path) -> tuple[tuple[int, int], ...]:
    """Changes when any of the company's files does."""
    paths = (*(folder / name for name in _FILES.values()), *_article_files(folder))
    found = (path.stat() for path in paths if path.exists())
    return tuple((stat.st_mtime_ns, stat.st_size) for stat in found)


def read_yaml(path: Path) -> Any:
    return _yaml(path, _text(path))


def _article_files(folder: Path) -> list[Path]:
    return sorted((folder / _ARTICLES).glob("*.md"))


def _article(path: Path) -> dict[str, Any]:
    """An article is its settings between two lines of ---, a title and the text."""
    opening, settings, content = [*_text(path).split("---\n", maxsplit=2), "", ""][:3]
    title, _, body = content.strip().partition("\n")
    if opening or not title.startswith("# "):
        raise ConfigError(f"{path} has to start with settings between --- lines and a # title")
    values = _yaml(path, settings)
    if not isinstance(values, dict):
        raise ConfigError(f"{path}: the settings are not names with values")
    return {**values, "title": title.removeprefix("# ").strip(), "body": body.strip()}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror}") from error


def _yaml(path: Path, text: str) -> Any:
    try:
        return yaml.safe_load(text)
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
