"""A stand-in for Telegram's bot interface, with the employees who write to the bot."""

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from officeit.core.company import Company
from officeit.fakes.hooks import JsonBody

type Item = dict[str, Any]

_LONGEST_WAIT_S = 25


@dataclass
class Chat:
    """One employee's private chat with the bot."""

    id: int
    login: str
    mobile: str
    messages: list[Item] = field(default_factory=list)

    @property
    def said(self) -> list[str]:
        """What the bot has said, in order."""
        return [message["text"] for message in self.messages if message["from"]["is_bot"]]


class FakeTelegram:
    def __init__(
        self, token: str, admin_chat: str, company: Company, now: Callable[[], datetime]
    ) -> None:
        self._token = token
        self._admin_chat = admin_chat
        self.admin: list[str] = []  # what the administrator's chat was told
        self.down = False
        # The number of a chat never changes, whoever joins or leaves in the meantime.
        chats = [
            Chat(int(person.mobile[-9:]), person.login, person.mobile)
            for person in company.people
            if person.mobile
        ]
        self._chats = {chat.id: chat for chat in chats}
        self._files: dict[str, bytes] = {}
        self._updates: list[Item] = []
        # Numbers keep growing after a restart, or the integration would take new messages for
        # ones it has read.
        self._last_id = int(now().timestamp())
        self._changed = threading.Condition()

    # What employees do

    def chat(self, login: str) -> Chat:
        return next(chat for chat in self._chats.values() if chat.login == login)

    def write(
        self, login: str, text: str = "", *, photo: bytes | None = None, answer_to: str = ""
    ) -> None:
        """Write to the bot, or answer to its latest message with these words in it."""
        chat = self.chat(login)
        found = [m for m in chat.messages if answer_to and answer_to in m.get("text", "")]
        message = self._message(chat, is_bot=False)
        if found:
            message["reply_to_message"] = found[-1]
        if photo is None:
            message["text"] = text
        else:
            self._files[f"photo-{message['message_id']}"] = photo
            message["caption"] = text
            sizes = ({"file_id": "too-small"}, {"file_id": f"photo-{message['message_id']}"})
            message["photo"] = list(sizes)
        self._deliver(message=message)

    def share_number(self, login: str, *, of: str | None = None) -> None:
        """Press the button that sends one's own number, or send somebody else's contact."""
        chat, owner = self.chat(login), self.chat(of or login)
        message = self._message(chat, is_bot=False)
        # Telegram gives the number without a plus.
        message["contact"] = {"phone_number": owner.mobile.lstrip("+"), "user_id": owner.id}
        self._deliver(message=message)

    def press(self, login: str, label: str) -> None:
        """Press a button under the latest message that has one with this label."""
        for message in reversed(self.chat(login).messages):
            rows = message.get("reply_markup", {}).get("inline_keyboard", ())
            for button in (button for row in rows for button in row):
                if button["text"] == label:
                    query = {"id": self._next_id(), "message": message}
                    self._deliver(callback_query={**query, "data": button["callback_data"]})
                    return
        raise LookupError(f"{login} sees no button {label!r}")

    # The interface

    def router(self) -> APIRouter:
        bot = APIRouter()
        methods: dict[str, Callable[..., Item]] = {
            "getMe": self._get_me,
            "getUpdates": self._get_updates,
            "sendMessage": self._send,
            "answerCallbackQuery": self._answer,
            "editMessageReplyMarkup": self._edit_markup,
            "getFile": self._get_file,
        }
        for method, endpoint in methods.items():
            bot.add_api_route(f"/bot{self._token}/{method}", endpoint, methods=["POST"])
        bot.add_api_route(f"/file/bot{self._token}/{{path}}", self._file, methods=["GET"])
        # For `officeit desk write` and `officeit desk chat`: not part of Telegram.
        bot.add_api_route("/people/{login}", self._person_writes, methods=["POST"])
        bot.add_api_route("/people/{login}", self._conversation, methods=["GET"])
        return bot

    def _get_me(self) -> Item:
        self._up()
        return {"ok": True, "result": {"id": 1, "is_bot": True, "username": "autolan_it_bot"}}

    def _get_updates(self, body: JsonBody) -> Item:
        self._up()
        with self._changed:
            # Asking for an update confirms every earlier one.
            self._updates = [u for u in self._updates if u["update_id"] >= body["offset"]]
            if not self._updates:
                self._changed.wait(min(body["timeout"], _LONGEST_WAIT_S))
            return {"ok": True, "result": list(self._updates)}

    def _send(self, body: JsonBody) -> Item:
        self._up()
        if str(body["chat_id"]) == self._admin_chat:
            self.admin.append(body["text"])
            return {"ok": True, "result": {"message_id": self._next_id()}}
        chat = self._chats.get(int(body["chat_id"]))
        if chat is None:
            raise HTTPException(400, "Bad Request: chat not found")
        message = self._message(chat, is_bot=True)
        message["text"] = body["text"]
        if "reply_markup" in body:
            message["reply_markup"] = body["reply_markup"]
        answered = body.get("reply_parameters", {}).get("message_id")
        original = [m for m in chat.messages if m["message_id"] == answered]
        if original:
            message["reply_to_message"] = original[0]
        return {"ok": True, "result": {"message_id": message["message_id"]}}

    def _answer(self, _body: JsonBody) -> Item:
        self._up()
        return {"ok": True, "result": True}

    def _edit_markup(self, body: JsonBody) -> Item:
        self._up()
        messages = self._chats[int(body["chat_id"])].messages
        message = next(m for m in messages if m["message_id"] == body["message_id"])
        if message.pop("reply_markup", None) is None:
            raise HTTPException(400, "Bad Request: message is not modified")
        return {"ok": True, "result": True}

    def _get_file(self, body: JsonBody) -> Item:
        self._up()
        name = body["file_id"]
        return {"ok": True, "result": {"file_path": name, "file_size": len(self._files[name])}}

    def _file(self, path: str) -> Response:
        return Response(self._files[path], media_type="application/octet-stream")

    def _person_writes(self, login: str, body: JsonBody) -> Item:
        try:
            if "press" in body:
                self.press(login, body["press"])
            elif body.get("share_number"):
                self.share_number(login)
            else:
                self.write(login, body["text"])
        except (LookupError, StopIteration) as error:
            raise HTTPException(404, str(error) or "nobody has this login") from error
        return {"ok": True}

    def _conversation(self, login: str) -> list[Item]:
        def buttons(message: Item) -> list[str]:
            markup = message.get("reply_markup", {})
            rows = markup.get("inline_keyboard") or markup.get("keyboard") or ()
            return [button["text"] for row in rows for button in row]

        return [
            {
                "bot": message["from"]["is_bot"],
                "text": message.get("text") or message.get("caption") or "",
                "buttons": buttons(message),
            }
            for message in self.chat(login).messages
        ]

    def _message(self, chat: Chat, *, is_bot: bool) -> Item:
        message = {
            "message_id": self._next_id(),
            "chat": {"id": chat.id, "type": "private"},
            "from": {"id": 1 if is_bot else chat.id, "is_bot": is_bot},
        }
        chat.messages.append(message)
        return message

    def _deliver(self, **update: Item) -> None:
        with self._changed:
            self._updates.append({"update_id": self._next_id(), **update})
            self._changed.notify_all()

    def _next_id(self) -> int:
        self._last_id += 1
        return self._last_id

    def _up(self) -> None:
        if self.down:
            raise HTTPException(502, "Bad Gateway")
