"""Telegram: messages to the administrator's chat, and the bot that employees write to."""

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from officeit.adapters.http import TIMEOUT, Api
from officeit.errors import RejectedError

BASE_URL = "https://api.telegram.org"
LISTEN_S = 25  # how long Telegram may hold a request open while nobody writes

_LONGEST_TEXT = 4000  # Telegram's limit is 4096
_LARGEST_FILE = 10 * 1024 * 1024

log = logging.getLogger(__name__)

type Buttons = Sequence[tuple[str, str]]  # what it says, and what comes back when it is pressed


class Notifier(Protocol):
    def send(self, text: str) -> None: ...


class LogNotifier:
    """Used when no Telegram chat is configured."""

    def send(self, text: str) -> None:
        log.warning("no Telegram chat is configured; the message was: %s", text)


def files_url(bot_token: str, base_url: str) -> str:
    return f"{base_url}/file/bot{bot_token}"


def telegram_api(bot_token: str, base_url: str) -> Api:
    timeout = httpx.Timeout(TIMEOUT.read, connect=TIMEOUT.connect, read=LISTEN_S + 10)
    client = httpx.Client(base_url=f"{base_url}/bot{bot_token}", timeout=timeout)
    return Api("Telegram", client)


class Telegram:
    def __init__(self, api: Api, chat_id: str) -> None:
        self._api = api
        self._chat_id = chat_id

    def send(self, text: str) -> None:
        body = {"chat_id": self._chat_id, "text": text, "disable_web_page_preview": True}
        self._api.write("POST", "/sendMessage", body)


@dataclass(frozen=True)
class Message:
    """Something a person did in their private chat with the bot."""

    update_id: int
    chat_id: int
    message_id: int
    text: str = ""
    file_id: str | None = None
    file_name: str = ""
    about: int | None = None  # the ticket, when they answer to what the bot said about one
    phone: str | None = None  # their own number, vouched for by Telegram
    button: str | None = None
    callback_id: str | None = None


class Bot:
    def __init__(self, api: Api, files_url: str) -> None:
        self._api = api
        self._files_url = files_url

    def listen(self, after: int, wait_s: int) -> tuple[list[Message], int]:
        """What came in, and the number to continue from."""
        updates = self._api.write(
            "POST",
            "/getUpdates",
            {"offset": after, "timeout": wait_s, "allowed_updates": ["message", "callback_query"]},
            repeatable=True,
        )["result"]
        messages = [message for update in updates if (message := _message(update)) is not None]
        return messages, max((update["update_id"] + 1 for update in updates), default=after)

    def say(
        self,
        chat_id: int,
        text: str,
        *,
        buttons: Buttons = (),
        reply_to: int | None = None,
        ask_number: bool = False,
    ) -> None:
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:_LONGEST_TEXT],
            "link_preview_options": {"is_disabled": True},
        }
        if reply_to is not None:
            answered = {"message_id": reply_to, "allow_sending_without_reply": True}
            body["reply_parameters"] = answered
        if ask_number:
            key = {"text": "Поділитися своїм номером", "request_contact": True}
            body["reply_markup"] = {"keyboard": [[key]], "resize_keyboard": True}
        elif buttons:
            keys = [{"text": label, "callback_data": data} for label, data in buttons]
            # Two fit side by side on a phone.
            rows = [keys] if len(keys) <= 2 else [[key] for key in keys]
            body["reply_markup"] = {"inline_keyboard": rows}
        self._api.write("POST", "/sendMessage", body)

    def welcome(self, chat_id: int, text: str) -> None:
        """Say something and take away the button that asked for the number."""
        body = {"chat_id": chat_id, "text": text, "reply_markup": {"remove_keyboard": True}}
        self._api.write("POST", "/sendMessage", body)

    def pressed(self, message: Message) -> None:
        """Stop the button's waiting circle and take the buttons away.

        Telegram refuses both when they come late or twice, and what the person has chosen
        counts all the same.
        """
        where = {"chat_id": message.chat_id, "message_id": message.message_id}
        for path, body in {
            "/answerCallbackQuery": {"callback_query_id": message.callback_id},
            "/editMessageReplyMarkup": where,
        }.items():
            try:
                self._api.write("POST", path, body)
            except RejectedError as error:
                log.info("%s", error)

    def download(self, file_id: str) -> bytes | None:
        """The file, or None when it is larger than a screenshot can be."""
        found = self._api.write("POST", "/getFile", {"file_id": file_id}, repeatable=True)["result"]
        if found.get("file_size", 0) > _LARGEST_FILE:
            return None
        return self._api.download(f"{self._files_url}/{found['file_path']}")


def _message(update: Mapping[str, Any]) -> Message | None:
    if "callback_query" in update:
        return _press(update["update_id"], update["callback_query"])
    message = update.get("message")
    # In groups the bot only speaks; it does not take what colleagues say there for requests.
    if message is None or message["chat"]["type"] != "private":
        return None
    file_id, file_name = _file(message)
    return Message(
        update_id=update["update_id"],
        chat_id=message["chat"]["id"],
        message_id=message["message_id"],
        text=message.get("text") or message.get("caption") or "",
        file_id=file_id,
        file_name=file_name,
        about=_ticket_in(message.get("reply_to_message") or {}),
        phone=_own_number(message),
    )


def _press(update_id: int, query: Mapping[str, Any]) -> Message | None:
    shown = query.get("message")
    if shown is None:  # too old for Telegram to remember
        return None
    # The bot answers to what a person wrote, so their words are at hand when they press.
    answered = shown.get("reply_to_message") or {}
    file_id, file_name = _file(answered)
    return Message(
        update_id=update_id,
        chat_id=shown["chat"]["id"],
        message_id=shown["message_id"],
        text=answered.get("text") or answered.get("caption") or "",
        file_id=file_id,
        file_name=file_name,
        button=query.get("data"),
        callback_id=query["id"],
    )


def _file(message: Mapping[str, Any]) -> tuple[str | None, str]:
    if "photo" in message:
        # Several sizes of the same picture, the largest last.
        return message["photo"][-1]["file_id"], f"знімок-{message['message_id']}.jpg"
    if "document" in message:
        document = message["document"]
        return document["file_id"], document.get("file_name") or f"файл-{message['message_id']}"
    return None, ""


def _ticket_in(answered: Mapping[str, Any]) -> int | None:
    if not answered.get("from", {}).get("is_bot"):
        return None
    found = re.search(r"№(\d+)", answered.get("text", ""))
    return int(found[1]) if found else None


def _own_number(message: Mapping[str, Any]) -> str | None:
    """A contact proves something only when it is the sender's own, not one from their book."""
    contact = message.get("contact")
    if contact is None or contact.get("user_id") != message["from"]["id"]:
        return None
    return str(contact["phone_number"])
