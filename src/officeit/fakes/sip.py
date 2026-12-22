"""A small SIP phone: registers, calls, answers, presses keys and listens.

It stands in for people in the tests and for the telephony provider in the demo. The tests'
announcements are pure tones, one pitch each, so a phone can tell which one it heard.
"""

import hashlib
import math
import re
import secrets
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from itertools import pairwise

HOST = "127.0.0.1"
RATE = 8000
FRAME = 160  # samples in 20 ms
_EVENT_PT = 101
_DTMF = {**{str(digit): digit for digit in range(10)}, "*": 10, "#": 11}


@dataclass
class Message:
    start: str
    headers: list[tuple[str, str]]
    body: str

    @classmethod
    def parse(cls, data: bytes) -> "Message":
        head, _, body = data.decode("utf-8", "replace").partition("\r\n\r\n")
        start, *lines = head.split("\r\n")
        pairs = [line.partition(":") for line in lines]
        return cls(start, [(name.strip().lower(), value.strip()) for name, _, value in pairs], body)

    def __getitem__(self, name: str) -> str:
        return next((value for key, value in self.headers if key == name), "")

    @property
    def method(self) -> str:
        return "" if self.status else self.start.split(" ", 1)[0]

    @property
    def status(self) -> int:
        return int(self.start.split(" ")[1]) if self.start.startswith("SIP/2.0 ") else 0


@dataclass
class Dialog:
    """One call leg, as seen by this phone."""

    call_id: str
    local: str
    remote: str
    target: str
    media: socket.socket
    invite: Message | None = None
    answered: threading.Event = field(default_factory=threading.Event)
    ended: threading.Event = field(default_factory=threading.Event)
    media_to: tuple[str, int] | None = None
    audio: bytearray = field(default_factory=bytearray)
    status: int = 0
    cseq: int = 1


class Phone:
    """Lives on its own UDP port. `answer_after_s=None` lets it ring without picking up."""

    def __init__(
        self,
        server: tuple[str, int],
        user: str = "",
        password: str = "",
        *,
        host: str = HOST,
        port: int = 0,
        answer_after_s: float | None = 0.3,
        hang_up_after_s: float | None = None,
    ) -> None:
        self.server = server
        self.host = host
        self.user = user
        self.password = password
        self.answer_after_s = answer_after_s
        self.hang_up_after_s = hang_up_after_s
        self.received: list[Dialog] = []
        self._dialogs: dict[str, Dialog] = {}
        self._replies: dict[str, Message] = {}
        self._reply_arrived = threading.Condition()
        self._closing = threading.Event()
        self._registered = False
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind((host, port))
        self._socket.settimeout(0.1)
        self.port = self._socket.getsockname()[1]
        self._threads: list[threading.Thread] = []
        self._start(self._listen)

    def close(self) -> None:
        if self._registered:
            self.register(expires=0)
        self._closing.set()
        for dialog in list(self._dialogs.values()):
            dialog.ended.set()
        for thread in self._threads:
            thread.join(timeout=5)
        for dialog in self._dialogs.values():
            dialog.media.close()
        self._socket.close()

    def register(self, expires: int = 120) -> int:
        """Register, or sign off with `expires=0`, and return the final status code."""
        call_id = secrets.token_hex(8)
        uri = f"sip:{self.server[0]}"
        me = f"<sip:{self.user}@{self.server[0]}>"
        lines = [f"To: {me}", self._contact(), f"Expires: {expires}"]
        from_ = f"{me};tag={secrets.token_hex(4)}"
        reply = self._ask("REGISTER", uri, call_id, 1, [f"From: {from_}", *lines])
        if reply.status == 401:
            lines.append(self._authorization("REGISTER", uri, reply))
            reply = self._ask("REGISTER", uri, call_id, 2, [f"From: {from_}", *lines])
        self._registered = reply.status == 200 and expires > 0
        return reply.status

    def decline(self) -> None:
        """Refuse the call that is ringing now, as a busy phone does."""
        dialog = self.received[-1]
        if dialog.invite is None:
            raise RuntimeError("nothing is ringing")
        self._reply(dialog.invite, "486 Busy Here", dialog)
        dialog.ended.set()

    def call(self, number: str, caller: str | None = None) -> Dialog:
        """Start a call. Wait on the dialog's `answered` and `ended`."""
        dialog = Dialog(
            call_id=secrets.token_hex(8),
            local=f"<sip:{caller or self.user}@{self.host}>;tag={secrets.token_hex(4)}",
            remote=f"<sip:{number}@{self.server[0]}>",
            target=f"sip:{number}@{self.server[0]}:{self.server[1]}",
            media=_media_socket(self.host),
        )
        self._dialogs[dialog.call_id] = dialog
        self._start(self._place, dialog)
        return dialog

    def press(self, dialog: Dialog, keys: str) -> None:
        for key in keys:
            self._send_key(dialog, _DTMF[key])
            time.sleep(0.15)

    def hang_up(self, dialog: Dialog) -> None:
        if not dialog.ended.is_set():
            dialog.cseq += 1
            lines = [f"From: {dialog.local}", f"To: {dialog.remote}"]
            self._request("BYE", dialog.target, dialog.call_id, dialog.cseq, lines)
            dialog.ended.set()

    # Signalling

    def _listen(self) -> None:
        while not self._closing.is_set():
            try:
                data, _ = self._socket.recvfrom(8192)
            except TimeoutError:
                continue
            if data.strip():
                self._handle(Message.parse(data))

    def _handle(self, message: Message) -> None:
        if message.status:
            with self._reply_arrived:
                self._replies[f"{message['call-id']} {message['cseq']}"] = message
                self._reply_arrived.notify_all()
            return
        dialog = self._dialogs.get(message["call-id"])
        if message.method == "INVITE" and dialog is None:
            self._ring(message)
        elif message.method in {"OPTIONS", "NOTIFY", "UPDATE", "INVITE"}:
            self._reply(message, "200 OK", dialog)
        elif message.method == "BYE" and dialog:
            self._reply(message, "200 OK", dialog)
            dialog.ended.set()
        elif message.method == "CANCEL" and dialog and dialog.invite:
            self._reply(message, "200 OK", dialog)
            self._reply(dialog.invite, "487 Request Terminated", dialog)
            dialog.ended.set()

    def _ring(self, invite: Message) -> None:
        contact = re.search(r"<([^>]+)>", invite["contact"])
        dialog = Dialog(
            call_id=invite["call-id"],
            local=f"{invite['to']};tag={secrets.token_hex(4)}",
            remote=invite["from"],
            target=contact[1] if contact else "",
            media=_media_socket(self.host),
            invite=invite,
            media_to=_media_address(invite.body),
        )
        self._dialogs[dialog.call_id] = dialog
        self.received.append(dialog)
        self._reply(invite, "180 Ringing", dialog)
        if self.answer_after_s is not None:
            self._start(self._pick_up, dialog, self.answer_after_s)

    def _pick_up(self, dialog: Dialog, after_s: float) -> None:
        if dialog.ended.wait(after_s) or dialog.invite is None:
            return
        self._reply(dialog.invite, "200 OK", dialog, _sdp(dialog.media))
        dialog.answered.set()
        self._start(self._talk, dialog)
        if self.hang_up_after_s is not None and not dialog.ended.wait(self.hang_up_after_s):
            self.hang_up(dialog)

    def _place(self, dialog: Dialog) -> None:
        lines = [f"From: {dialog.local}", f"To: {dialog.remote}", self._contact()]
        reply = self._ask("INVITE", dialog.target, dialog.call_id, 1, lines, _sdp(dialog.media))
        if reply.status in {401, 407}:
            self._ack(dialog, reply)
            dialog.cseq = 2
            lines.append(self._authorization("INVITE", dialog.target, reply))
            reply = self._ask("INVITE", dialog.target, dialog.call_id, 2, lines, _sdp(dialog.media))
        dialog.status = reply.status
        dialog.remote = reply["to"] or dialog.remote
        self._ack(dialog, reply)
        if reply.status == 200:
            dialog.media_to = _media_address(reply.body)
            dialog.answered.set()
            self._talk(dialog)
        else:
            dialog.ended.set()

    def _ack(self, dialog: Dialog, reply: Message) -> None:
        if not reply["to"]:
            return  # nobody answered at all
        lines = [f"From: {dialog.local}", f"To: {reply['to']}"]
        self._request("ACK", dialog.target, dialog.call_id, dialog.cseq, lines)

    def _ask(
        self, method: str, uri: str, call_id: str, cseq: int, lines: list[str], body: str = ""
    ) -> Message:
        """Send a request and wait for its final answer."""
        self._request(method, uri, call_id, cseq, lines, body)
        deadline = time.monotonic() + 90
        key = f"{call_id} {cseq} {method}"
        with self._reply_arrived:
            while (reply := self._replies.get(key)) is None or reply.status < 200:
                if self._closing.is_set() or time.monotonic() > deadline:
                    return Message("SIP/2.0 408 No answer", [], "")
                self._reply_arrived.wait(0.1)
            return reply

    def _request(
        self, method: str, uri: str, call_id: str, cseq: int, lines: list[str], body: str = ""
    ) -> None:
        via = f"Via: SIP/2.0/UDP {self.host}:{self.port};rport;branch=z9hG4bK{secrets.token_hex(6)}"
        head = [f"{method} {uri} SIP/2.0", via, "Max-Forwards: 70", *lines]
        self._send([*head, f"Call-ID: {call_id}", f"CSeq: {cseq} {method}"], body)

    def _reply(self, request: Message, status: str, dialog: Dialog | None, body: str = "") -> None:
        to = dialog.local if dialog and dialog.invite else request["to"]
        vias = [f"Via: {value}" for name, value in request.headers if name == "via"]
        head = [f"SIP/2.0 {status}", *vias, f"From: {request['from']}", f"To: {to}"]
        tail = [f"Call-ID: {request['call-id']}", f"CSeq: {request['cseq']}", self._contact()]
        self._send([*head, *tail], body)

    def _send(self, lines: list[str], body: str) -> None:
        kind = ["Content-Type: application/sdp"] if body else []
        text = "\r\n".join([*lines, *kind, f"Content-Length: {len(body)}", "", body])
        self._socket.sendto(text.encode(), self.server)

    def _contact(self) -> str:
        return f"Contact: <sip:{self.user or 'provider'}@{self.host}:{self.port}>"

    def _authorization(self, method: str, uri: str, challenge: Message) -> str:
        proxy = challenge.status == 407
        header = challenge["proxy-authenticate" if proxy else "www-authenticate"]
        given = dict(re.findall(r'(\w+)="?([^",]+)"?', header))
        realm, nonce, cnonce = given["realm"], given["nonce"], secrets.token_hex(4)
        ha1 = _md5(f"{self.user}:{realm}:{self.password}")
        response = _md5(f"{ha1}:{nonce}:00000001:{cnonce}:auth:{_md5(f'{method}:{uri}')}")
        name = "Proxy-Authorization" if proxy else "Authorization"
        opaque = f', opaque="{given["opaque"]}"' if "opaque" in given else ""
        return (
            f'{name}: Digest username="{self.user}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{response}", algorithm=MD5, qop=auth, nc=00000001, '
            f'cnonce="{cnonce}"{opaque}'
        )

    # Sound

    def _talk(self, dialog: Dialog) -> None:
        """Send silence and keep what arrives until the call ends."""
        silence = b"\xd5" * FRAME
        sequence = 0
        next_frame = time.monotonic()
        while not dialog.ended.is_set() and not self._closing.is_set():
            if dialog.media_to:
                header = struct.pack("!BBHII", 0x80, 8, sequence & 0xFFFF, sequence * FRAME, 7)
                dialog.media.sendto(header + silence, dialog.media_to)
            sequence += 1
            next_frame += 0.02
            while (left := next_frame - time.monotonic()) > 0:
                dialog.media.settimeout(left)
                try:
                    packet = dialog.media.recv(2048)
                except TimeoutError:
                    break
                if packet[1] & 0x7F == 8:
                    dialog.audio += packet[12:]

    def _send_key(self, dialog: Dialog, event: int) -> None:
        if dialog.media_to is None:
            raise RuntimeError("no media yet, so no key can be sent")
        started = int(time.monotonic() * RATE) & 0xFFFFFFFF
        for index in range(8):
            last = index >= 5
            duration = min(index + 1, 6) * FRAME
            payload = struct.pack("!BBH", event, 0x8A if last else 0x0A, duration)
            marker = 0x80 if index == 0 else 0
            header = struct.pack("!BBHII", 0x80, marker | _EVENT_PT, 50000 + index, started, 7)
            dialog.media.sendto(header + payload, dialog.media_to)
            time.sleep(0.02)

    def _start(self, target: object, *args: object) -> None:
        thread = threading.Thread(target=target, args=args, daemon=True)  # type: ignore[arg-type]
        self._threads.append(thread)
        thread.start()


def heard(dialog: Dialog, tones: dict[str, int]) -> list[str]:
    """The announcements in what this side heard, in order, told apart by their pitch."""
    samples = [_LINEAR[byte] for byte in dialog.audio]
    window = RATE // 10
    found: list[str] = []
    for start in range(0, len(samples) - window, window):
        chunk = samples[start : start + window]
        if max(map(abs, chunk)) < 2000:
            continue
        crossings = sum((a < 0) != (b < 0) for a, b in pairwise(chunk))
        pitch = crossings * RATE / (2 * window)
        name = min(tones, key=lambda tone: abs(tones[tone] - pitch))
        if abs(tones[name] - pitch) < 40 and (not found or found[-1] != name):
            found.append(name)
    return found


def tone(pitch: int, seconds: float) -> bytes:
    """An A-law announcement of one pitch, for Asterisk to play."""
    count = int(RATE * seconds)
    levels = (round(12000 * math.sin(2 * math.pi * pitch * n / RATE)) for n in range(count))
    return bytes(_to_alaw(level) for level in levels)


def _alaw_level(byte: int) -> int:
    byte ^= 0x55
    exponent = (byte & 0x70) >> 4
    level = ((byte & 0x0F) << 4) + 8
    if exponent:
        level = (level + 0x100) << (exponent - 1)
    return level if byte & 0x80 else -level


_LINEAR = [_alaw_level(byte) for byte in range(256)]


def _to_alaw(level: int) -> int:
    return min(range(256), key=lambda byte: abs(_LINEAR[byte] - level))


def _media_socket(host: str) -> socket.socket:
    media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    media.bind((host, 0))
    return media


def _media_address(sdp: str) -> tuple[str, int] | None:
    host = re.search(r"^c=IN IP4 (\S+)", sdp, re.MULTILINE)
    port = re.search(r"^m=audio (\d+)", sdp, re.MULTILINE)
    return (host[1], int(port[1])) if host and port else None


def _sdp(media: socket.socket) -> str:
    host, port = media.getsockname()
    lines = [
        "v=0", f"o=- 1 1 IN IP4 {host}", "s=-", f"c=IN IP4 {host}", "t=0 0",
        f"m=audio {port} RTP/AVP 8 {_EVENT_PT}", "a=rtpmap:8 PCMA/8000",
        f"a=rtpmap:{_EVENT_PT} telephone-event/8000", f"a=fmtp:{_EVENT_PT} 0-15", "a=sendrecv",
    ]  # fmt: skip
    return "\r\n".join(lines) + "\r\n"


def _md5(text: str) -> str:
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()
