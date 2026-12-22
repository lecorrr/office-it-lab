import logging
from typing import Protocol

import httpx

from officeit.adapters.http import TIMEOUT, Api

BASE_URL = "https://api.telegram.org"

log = logging.getLogger(__name__)


class Notifier(Protocol):
    def send(self, text: str) -> None: ...


class LogNotifier:
    """Used when no Telegram chat is configured."""

    def send(self, text: str) -> None:
        log.warning("no Telegram chat is configured; the message was: %s", text)


def telegram_api(bot_token: str, base_url: str) -> Api:
    client = httpx.Client(base_url=f"{base_url}/bot{bot_token}", timeout=TIMEOUT)
    return Api("Telegram", client)


class Telegram:
    def __init__(self, api: Api, chat_id: str) -> None:
        self._api = api
        self._chat_id = chat_id

    def send(self, text: str) -> None:
        body = {"chat_id": self._chat_id, "text": text, "disable_web_page_preview": True}
        self._api.write("POST", "/sendMessage", body)
