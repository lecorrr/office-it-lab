"""The help desk as data: topics, deadlines, and the articles that answer common questions."""

import re
from collections.abc import Iterator, Mapping
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from officeit.core.model import Model, Slug

_STEP = re.compile(r"\d+\.\s+(?P<text>\S.*)")
_MARKUP = re.compile(r"\*\*|`")


class Level(Model):
    """How soon a ticket is answered and solved, in minutes of working time."""

    name: str
    answer_min: int = Field(ge=1)
    solve_min: int = Field(ge=1)
    urgency: int = Field(ge=1, le=5)  # GLPI's scale, 5 is the most urgent

    @model_validator(mode="after")
    def _answered_before_solved(self) -> Self:
        if self.answer_min >= self.solve_min:
            raise ValueError(f"level {self.name}: a ticket is solved before it is answered")
        return self


class Topic(Model):
    name: str
    level: Slug
    words: tuple[str, ...] = ()
    article: Slug | None = None


class Support(Model):
    levels: dict[Slug, Level]
    topics: dict[Slug, Topic]
    default_topic: Slug
    own_topic: Slug
    close_after_days: int = Field(ge=1)

    def level_of(self, topic: str) -> Level:
        return self.levels[self.topics[topic].level]

    def topic_named(self, name: str) -> str | None:
        return next((key for key, topic in self.topics.items() if topic.name == name), None)

    def topic_for(self, text: str) -> str:
        """The topic most of whose words the text contains; of equal ones the first."""
        words = _normal(text)
        hits = {key: sum(_mentions(words, w) for w in t.words) for key, t in self.topics.items()}
        best = max(hits, key=lambda key: hits[key])
        return best if hits[best] else self.default_topic

    def problems(self, articles: "Mapping[str, Article]") -> Iterator[str]:
        for key, topic in self.topics.items():
            if topic.level not in self.levels:
                yield f"topic {key} has an unknown level {topic.level!r}"
            if topic.article is not None and topic.article not in articles:
                yield f"topic {key} points to the article {topic.article!r}, which does not exist"
        for name, target in (("default", self.default_topic), ("own", self.own_topic)):
            if target not in self.topics:
                yield f"the {name} topic {target!r} is not described"
        for slug, article in articles.items():
            if article.topic not in self.topics:
                yield f"article {slug} has an unknown topic {article.topic!r}"


class Audience(StrEnum):
    STAFF = "staff"
    IT = "it"


class Article(Model):
    """A page of the knowledge base: company/articles/<slug>.md."""

    title: str = Field(min_length=1)
    topic: Slug
    audience: Audience
    body: str  # Markdown

    @property
    def steps(self) -> tuple[str, ...]:
        """The first numbered list, as plain text for a chat."""
        steps: list[str] = []
        for line in self.body.splitlines():
            if match := _STEP.match(line):
                steps.append(match["text"])
            elif steps and line.startswith("  "):
                steps[-1] += f" {line.strip()}"
            elif steps and line.strip():
                break
        return tuple(_MARKUP.sub("", step) for step in steps)


def _normal(text: str) -> str:
    return text.lower().replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").replace("ʼ", "'")


def _mentions(text: str, beginning: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(_normal(beginning))}", text) is not None
