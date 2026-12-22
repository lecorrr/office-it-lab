"""Phone numbers as people and providers write them, turned into one form: +380671234567."""

import re

_SEPARATORS = re.compile(r"[\s().\-\u2010-\u2015]")
_INTERNATIONAL = re.compile(r"\+[1-9][0-9]{7,14}")
_UKRAINE_LENGTH = len("+380671234567")


def to_e164(raw: str) -> str | None:
    """Return the number in E.164 form, or None when it is not a full phone number."""
    number = _SEPARATORS.sub("", raw)
    if number.startswith("00"):
        number = "+" + number[2:]
    elif re.fullmatch(r"380[0-9]{9}", number):
        number = "+" + number
    elif re.fullmatch(r"80[0-9]{9}", number):
        number = "+3" + number
    elif re.fullmatch(r"0[0-9]{9}", number):
        number = "+38" + number
    if not _INTERNATIONAL.fullmatch(number):
        return None
    if number.startswith("+380") and len(number) != _UKRAINE_LENGTH:
        return None
    return number


def pretty(number: str) -> str:
    """+380671234567 as +380 67 123 45 67; other countries' numbers are left as they are."""
    if number.startswith("+380") and len(number) == _UKRAINE_LENGTH:
        return f"+380 {number[4:6]} {number[6:9]} {number[9:11]} {number[11:]}"
    return number
