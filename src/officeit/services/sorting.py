"""Gives a request for help its topic, and measures how often that topic is the right one."""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from pydantic import TypeAdapter, ValidationError

from officeit.adapters.ollama import Ollama
from officeit.company import read_yaml
from officeit.core import sorting
from officeit.core.support import Support
from officeit.errors import ConfigError, RemoteError

log = logging.getLogger(__name__)


class Sorter:
    def __init__(self, support: Support, model: Ollama | None) -> None:
        self._support = support
        self._model = model
        self._task = sorting.task(support)
        self._schema = sorting.answer_schema(support)

    def topic_for(self, text: str) -> str:
        """What the model says. The words in support.yaml decide when it cannot."""
        try:
            topic = self.ask(text)
        except RemoteError as error:
            log.warning("a request is sorted by its words: %s", error)
            topic = None
        return topic or self._support.topic_for(text)

    def ask(self, text: str) -> str | None:
        """The model's choice. None when there is no model, or when it names no topic."""
        if self._model is None:
            return None
        answer = self._model.ask(self._task, sorting.request(text), self._schema)
        topic = sorting.read_answer(answer, self._support)
        by = f"{self._model.model}, prompt {sorting.PROMPT}"
        if topic is None:
            log.warning("%s: the answer is not a topic: %.80s", by, answer)
        else:
            log.info("%s: a request is about %s", by, topic)
        return topic


# How good it is


@dataclass(frozen=True)
class Case:
    """A request whose right topic was given by a person."""

    group: str
    topic: str
    text: str


@dataclass(frozen=True)
class Score:
    name: str
    answers: tuple[tuple[Case, str | None], ...]
    seconds: tuple[float, ...]

    @property
    def wrong(self) -> list[tuple[Case, str | None]]:
        return [(case, given) for case, given in self.answers if given != case.topic]

    def share(self, name: str = "") -> str:
        """How many are right: of all, or of one topic or group."""
        judged = [
            given == case.topic
            for case, given in self.answers
            if name in {"", case.topic, case.group}
        ]
        return f"{sum(judged)} of {len(judged)}"


_CASES = TypeAdapter(dict[str, dict[str, tuple[str, ...]]])


def load_cases(path: Path, support: Support) -> tuple[Case, ...]:
    try:
        groups = _CASES.validate_python(read_yaml(path))
    except ValidationError as error:
        raise ConfigError(f"{path}: {error.errors()[0]['msg']}") from error
    cases = tuple(
        Case(group, topic, text)
        for group, topics in groups.items()
        for topic, texts in topics.items()
        for text in texts
    )
    if unknown := {case.topic for case in cases} - support.topics.keys():
        raise ConfigError(f"{path}: support.yaml has no topic {', '.join(sorted(unknown))}")
    return cases


def measure(
    name: str,
    sort: Callable[[str], str | None],
    cases: Sequence[Case],
    clock: Callable[[], float] = time.perf_counter,
) -> Score:
    answers, seconds = [], []
    for case in cases:
        started = clock()
        answers.append((case, sort(case.text)))
        seconds.append(clock() - started)
    return Score(name, tuple(answers), tuple(seconds))


def describe_scores(scores: Sequence[Score]) -> str:
    """How well each way of sorting did, on what, and the mistakes of the last one."""
    last = scores[-1]
    cases = [case for case, _ in last.answers]
    names = [*(case.topic for case in cases), *(case.group for case in cases)]
    lines = [f"{len(cases)} requests with a known topic", *map(_summary, scores), ""]
    lines.append(_row("", [score.name for score in scores]))
    lines += [_row(name, [score.share(name) for score in scores]) for name in dict.fromkeys(names)]
    lines += ["", f"Mistakes of {last.name}: {len(last.wrong)}"]
    lines += [
        f"  {given or 'no topic'}, not {case.topic}: {case.text}" for case, given in last.wrong
    ]
    return "\n".join(lines)


def _summary(score: Score) -> str:
    total = len(score.answers)
    low, high = interval(total - len(score.wrong), total)
    return (
        f"  {score.name}: {score.share()}, 95% interval {low:.0%} to {high:.0%},"
        f" median {median(score.seconds):.2f} s, slowest {max(score.seconds):.2f} s"
    )


def _row(name: str, cells: Sequence[str]) -> str:
    return f"  {name:12}" + "".join(f"{cell:>26}" for cell in cells)


def interval(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson's interval for a share: where the true one is likely to be."""
    share = passed / total
    spread = 1 + z * z / total
    centre = (share + z * z / (2 * total)) / spread
    half = z * ((share * (1 - share) / total + z * z / (4 * total * total)) ** 0.5) / spread
    return max(0.0, centre - half), min(1.0, centre + half)
