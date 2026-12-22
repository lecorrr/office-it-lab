"""Tickets of the help desk, and how text travels between a chat and GLPI's HTML."""

import html
import re
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from html.parser import HTMLParser

_TITLE_LENGTH = 80
_BLOCKS = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "h1", "h2", "h3", "pre", "blockquote"}


class Status(IntEnum):
    """GLPI's own numbers."""

    NEW = 1
    ASSIGNED = 2
    PLANNED = 3
    WAITING = 4
    SOLVED = 5
    CLOSED = 6

    @property
    def is_open(self) -> bool:
        return self < Status.SOLVED


@dataclass(frozen=True)
class NewTicket:
    title: str
    text: str
    topic: str  # its name in GLPI
    urgency: int
    external_id: str  # ours, so that a repeated attempt finds the first one
    login: str | None = None  # who asks; None for the integration's own tasks
    is_request: bool = False  # as opposed to something that broke


@dataclass(frozen=True)
class Ticket:
    id: int
    title: str
    status: Status
    topic: str | None
    external_id: str
    opened_at: datetime
    changed_at: datetime
    answer_by: datetime | None = None
    solve_by: datetime | None = None
    answered_at: datetime | None = None
    solved_at: datetime | None = None


@dataclass(frozen=True)
class Note:
    """What somebody wrote in a ticket: a message, a private remark, or the solution."""

    id: int
    author: str | None
    text: str
    written_at: datetime
    private: bool = False


def title_of(message: str) -> str:
    """The first line of a message, cut at a word."""
    line = next((line.strip() for line in message.splitlines() if line.strip()), "Без тексту")
    if len(line) <= _TITLE_LENGTH:
        return line
    return line[: _TITLE_LENGTH - 1].rsplit(maxsplit=1)[0].rstrip(" ,.;:") + "…"


def to_html(text: str) -> str:
    return "<br>".join(html.escape(line) for line in text.strip().splitlines())


def from_html(content: str) -> str:
    """What a technician typed in GLPI's editor, as lines of plain text."""
    reader = _Reader()
    reader.feed(content)
    reader.close()
    lines = (" ".join(line.split()) for line in "".join(reader.parts).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        elif tag == "img":
            self.parts.append("[зображення]")

    def handle_endtag(self, tag: str) -> None:
        if tag == "p":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data.replace("\n", " "))
