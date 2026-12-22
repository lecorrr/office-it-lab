"""Calls the office the way a client would, through a stand-in for the telephony provider."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from officeit.fakes.sip import Dialog, Phone

_MENU_S = 25  # longer than the greeting and the menu together
_RING_S = 60


@dataclass(frozen=True)
class Attempt:
    """One call from a client. `answer` is an extension with its password: a stand-in phone
    registers there and picks up, for when there is no real one."""

    main_number: str
    client: str
    press: str = ""
    press_after_s: float = 6
    talk_s: float = 5
    answer: tuple[str, str] | None = None


def ring(
    server: tuple[str, int], provider_host: str, attempt: Attempt, say: Callable[[str], None]
) -> bool:
    """Place the call and return whether somebody picked up."""
    provider = Phone(server, host=provider_host)
    colleague = Phone(server, *attempt.answer, answer_after_s=1) if attempt.answer else None
    try:
        if colleague is not None and colleague.register() != 200:
            say(f"Телефон {colleague.user} не зареєстровано: перевірте пароль")
            return False
        dialog = provider.call(attempt.main_number, attempt.client)
        if not dialog.answered.wait(_MENU_S):
            say(f"АТС не прийняла дзвінок (SIP {dialog.status or 'мовчить'})")
            return False
        say("АТС відповіла")
        if attempt.press:
            time.sleep(attempt.press_after_s)
            provider.press(dialog, attempt.press)
            say(f"Клієнт натиснув {attempt.press}")
        return _wait_for_colleague(provider, dialog, colleague, attempt.talk_s, say)
    finally:
        provider.close()
        if colleague is not None:
            colleague.close()


def _wait_for_colleague(
    provider: Phone,
    dialog: Dialog,
    colleague: Phone | None,
    talk_s: float,
    say: Callable[[str], None],
) -> bool:
    if colleague is None:
        # A real phone is ringing, and only its owner knows when they pick up.
        dialog.ended.wait(_RING_S)
        provider.hang_up(dialog)
        say("Дзвінок завершено")
        return True
    deadline = time.monotonic() + _RING_S
    while time.monotonic() < deadline and not dialog.ended.is_set():
        if colleague.received and colleague.received[0].answered.is_set():
            say(f"Відповів внутрішній номер {colleague.user}")
            time.sleep(talk_s)
            provider.hang_up(dialog)
            return True
        time.sleep(0.1)
    say("Ніхто не відповів")
    provider.hang_up(dialog)
    return False
