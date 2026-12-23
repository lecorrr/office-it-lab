"""Ollama: a language model on a machine of our own."""

from collections.abc import Mapping

import httpx

from officeit.adapters.http import Api
from officeit.errors import RejectedError

# The first question after a pause waits until the model is loaded.
_TIMEOUT = httpx.Timeout(30.0, connect=3.0)
_CONTEXT = 4096  # tokens; the task and the longest request take about half of it


def ollama_api(url: str) -> Api:
    # A person waits for the answer, and there is a way without the model: no second tries.
    return Api("Ollama", httpx.Client(base_url=url, timeout=_TIMEOUT), pauses_s=())


class Ollama:
    def __init__(self, api: Api, model: str) -> None:
        self._api = api
        self.model = model

    def ask(self, task: str, text: str, schema: Mapping[str, object]) -> str:
        """The model's answer to `text`, which Ollama makes follow the JSON schema."""
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": task}, {"role": "user", "content": text}],
            "format": schema,
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": _CONTEXT},
        }
        said = self._api.write("POST", "/api/chat", body, repeatable=True)
        message = said.get("message") if isinstance(said, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise RejectedError(f"Ollama: {self.model} answered without a text")
        return content
