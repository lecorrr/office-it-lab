"""Ollama: a language model on a machine of our own."""

from collections.abc import Mapping
from typing import Any

import httpx

from officeit.adapters.http import NO_SECOND_TRY, Api
from officeit.errors import NotFoundError, RejectedError

_CONTEXT = 4096  # tokens; the task and the longest request take about half of it
# Ollama's own five minutes are over before the next person writes.
_KEEP_FOR = "10m"


def ollama_api(url: str, timeout_s: float) -> Api:
    # A person waits for the answer, and there is a way without the model: no second tries.
    client = httpx.Client(base_url=url, timeout=httpx.Timeout(timeout_s, connect=3.0))
    return Api("Ollama", client, pace=NO_SECOND_TRY)


class Ollama:
    def __init__(self, api: Api, model: str) -> None:
        self._api = api
        self.model = model

    def build(self) -> str:
        """Which file answers under the model's name: the name can be moved to another one."""
        for found in self._api.get("/api/tags")["models"]:
            if found["name"] in {self.model, f"{self.model}:latest"}:
                return f"{found['digest'][:12]}, {found['details']['quantization_level']}"
        raise NotFoundError(f"Ollama has no {self.model}: run `ollama pull {self.model}`")

    def load(self) -> None:
        """Put the model into memory, or keep it there for ten minutes more."""
        self._chat([])

    def ask(self, task: str, text: str, schema: Mapping[str, object]) -> str:
        """The model's answer to `text`, which Ollama makes follow the JSON schema."""
        messages = [{"role": "system", "content": task}, {"role": "user", "content": text}]
        said = self._chat(messages, format=schema, think=False)
        message = said.get("message") if isinstance(said, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise RejectedError(f"Ollama: {self.model} answered without a text")
        return content

    def _chat(self, messages: list[dict[str, str]], **more: object) -> Any:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": _KEEP_FOR,
            # The same every time: for another context Ollama loads the model anew.
            "options": {"temperature": 0, "num_ctx": _CONTEXT},
            **more,
        }
        return self._api.write("POST", "/api/chat", body, repeatable=True)
