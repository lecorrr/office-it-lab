"""Runs a scenario exported for Make, as far as this repository's needs it.

It follows Make's documentation and the form of modules that real scenarios export. It refuses
what it does not know, but it is not Make: only an import into an account proves the file.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

Module = dict[str, Any]
Outputs = dict[int, Any]

# The fields of "Make a request", version 3, as Make exports them. "data" and "contentType" are
# there only with a body.
_REQUEST_FIELDS = {
    "url", "serializeUrl", "method", "headers", "qs", "bodyType", "parseResponse", "timeout",
    "shareCookies", "ca", "rejectUnauthorized", "followRedirect", "useQuerystring", "gzip",
    "useMtls", "followAllRedirects",
}  # fmt: skip
_KNOWN = {
    ("gateway:CustomWebHook", 1), ("gateway:WebhookRespond", 1), ("builtin:BasicRouter", 1),
    ("builtin:Break", 1), ("util:SetVariables", 1), ("http:ActionSendDataBasicAuth", 3),
}  # fmt: skip


@dataclass(frozen=True)
class Answer:
    status: int
    body: Any


@dataclass
class Scenario:
    blueprint: dict[str, Any]
    client: httpx.Client  # signed in to NetHunt, as the keychain is
    base_url: str  # what stands in the blueprint's addresses for the client's own
    incomplete: list[tuple[list[Module], Outputs]] = field(default_factory=list)
    runs: int = 0  # modules started, which is what Make charges for

    def receive(self, body: dict[str, Any]) -> Answer | None:
        """The answer to the website, or None when the run was stored to be repeated."""
        trigger, *rest = self.blueprint["flow"]
        assert trigger["module"] == "gateway:CustomWebHook"
        self.runs = 1
        return self._run(rest, {trigger["id"]: body})

    def repeat(self) -> None:
        """What "Try again later" does once its interval has passed."""
        stored, self.incomplete = self.incomplete, []
        for flow, outputs in stored:
            first = {key: value for key, value in flow[0].items() if key != "filter"}
            self._run([first, *flow[1:]], outputs)

    def _run(self, flow: list[Module], outputs: Outputs) -> Answer | None:
        answer = None
        for index, module in enumerate(flow):
            assert (module["module"], module["version"]) in _KNOWN, module["module"]
            if "filter" in module and not _passes(module["filter"], outputs):
                return answer
            if module["module"] == "builtin:BasicRouter":
                answers = [self._run(route["flow"], outputs) for route in module["routes"]]
                return next((found for found in answers if found), answer)
            self.runs += 1
            try:
                outputs = {**outputs, module["id"]: self._start(module, outputs)}
            except httpx.HTTPError:
                (handler,) = module["onerror"]
                assert handler["module"] == "builtin:Break"
                assert handler["mapper"]["retry"]
                assert self.blueprint["metadata"]["scenario"]["dlq"], "nothing would be stored"
                self.incomplete.append((flow[index:], outputs))
                return answer
            if module["module"] == "gateway:WebhookRespond":
                answer = outputs[module["id"]]
        return answer

    def _start(self, module: Module, outputs: Outputs) -> Any:
        mapper = module["mapper"]
        if module["module"] == "util:SetVariables":
            return {item["name"]: fill(item["value"], outputs) for item in mapper["variables"]}
        if module["module"] == "gateway:WebhookRespond":
            assert mapper["headers"] == [{"key": "Content-Type", "value": "application/json"}]
            return Answer(int(mapper["status"]), json.loads(str(fill(mapper["body"], outputs))))
        return self._send(module, outputs)

    def _send(self, module: Module, outputs: Outputs) -> dict[str, Any]:
        mapper = module["mapper"]
        body = {"data", "contentType"} if mapper["bodyType"] else set()
        assert set(mapper) == _REQUEST_FIELDS | body
        assert module["parameters"]["handleErrors"], "a refusal would look like an answer"
        assert mapper["url"].startswith(self.base_url)
        path = str(fill(mapper["url"].removeprefix(self.base_url), outputs))
        query = {item["name"]: str(fill(item["value"], outputs)) for item in mapper["qs"]}
        content = str(fill(mapper["data"], outputs)).encode() if body else None
        headers = {"Content-Type": mapper["contentType"]} if body else {}
        answer = self.client.request(
            mapper["method"].upper(), path, params=query, content=content, headers=headers
        )
        answer.raise_for_status()
        return {"statusCode": answer.status_code, "data": answer.json()}


def _passes(condition: dict[str, Any], outputs: Outputs) -> bool:
    ((test,),) = condition["conditions"]
    value = fill(test["a"], outputs)
    assert isinstance(value, str), "how Make compares an empty value is not documented"
    found = re.search(_ascii_digits(test["b"]), value) is not None
    return {"text:pattern": found, "text:notpattern": not found}[test["o"]]


def fill(text: str, outputs: Outputs) -> Any:
    """Puts values in place of {{...}}. An expression alone keeps the type of its value."""
    alone = re.fullmatch(r"{{((?:(?!}}).)*)}}", text)
    if alone:
        return _Expression(alone[1], outputs).value()

    def shown(match: re.Match[str]) -> str:
        value = _Expression(match[1], outputs).value()
        return "" if value is None else str(value)

    return re.sub(r"{{(.*?)}}", shown, text)


class _Expression:
    _TOKEN = re.compile(
        r'\s*(?:(?P<text>"[^"]*")|(?P<path>\d+(?:\.\w+(?:\[\])?)+)|(?P<number>\d+)'
        r"|(?P<word>[A-Za-z]+)|(?P<mark>[();]))"
    )

    def __init__(self, source: str, outputs: Outputs) -> None:
        self._outputs = outputs
        self._tokens: list[tuple[str, str]] = []
        at = 0
        while at < len(source.rstrip()):
            match = self._TOKEN.match(source, at)
            assert match, f"not understood: {source[at:]}"
            self._tokens.append((str(match.lastgroup), str(match[str(match.lastgroup)])))
            at = match.end()

    def value(self) -> Any:
        found = self._next_value()
        assert not self._tokens, f"left over: {self._tokens}"
        return found

    def _next_value(self) -> Any:
        kind, token = self._tokens.pop(0)
        if kind == "text":
            return token[1:-1]
        if kind == "number":
            return int(token)
        if kind == "path":
            return self._look_up(token)
        if self._tokens[:1] != [("mark", "(")]:
            return {"emptystring": "", "space": " "}[token]
        self._tokens.pop(0)
        arguments = [self._next_value()]
        while self._tokens.pop(0) == ("mark", ";"):
            arguments.append(self._next_value())
        return _FUNCTIONS[token](*arguments)

    def _look_up(self, path: str) -> Any:
        number, *steps = path.split(".")
        value = self._outputs[int(number)]
        for step in steps:
            value = value.get(step.removesuffix("[]")) if isinstance(value, dict) else None
            if step.endswith("[]"):
                value = value[0] if value else None
        return value


def _replace(text: str, search: str, replacement: str) -> str:
    match = re.fullmatch(r"/(.+)/(g?)", search)
    assert match, "only regular expressions are used here"
    groups = re.sub(r"\$(\d)", r"\\g<\1>", replacement)
    return re.sub(_ascii_digits(match[1]), groups, text, count=0 if match[2] else 1)


def _ascii_digits(pattern: str) -> str:
    return pattern.replace(r"\d", "[0-9]")  # as in JavaScript


_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "replace": _replace,
    "trim": lambda text: text.strip(),
    "substring": lambda text, start, end: text[start:end],
    "ifempty": lambda value, otherwise: value or otherwise,
}
