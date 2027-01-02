"""Phone numbers as matching keys: everything becomes canonical E.164, offline."""

from __future__ import annotations

import functools
import re

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


def _resolve(text: str, region: str | None):
    """Parse and validate; Brazilian mobiles written with 8 digits are upgraded
    to the 9-digit form first, since they stopped being valid numbers."""
    try:
        number = phonenumbers.parse(text, region)
    except NumberParseException:
        return None
    if number.country_code == 55:
        national = str(number.national_number)
        if len(national) == 10 and national[2] in "6789":
            number = phonenumbers.parse(f"+55{national[:2]}9{national[2:]}", None)
    return number if phonenumbers.is_valid_number(number) else None


@functools.lru_cache(maxsize=65536)  # the same numbers come back from every source and signature
def normalize_phone(raw: str, default_region: str = "BR") -> str | None:
    """Raw phone text -> canonical E.164, or None when it is not a full number.

    Address books and older chat exports still carry Brazilian mobiles from
    before the ninth digit; both spellings map to the same key.
    """
    text = raw.replace("\xa0", " ").strip()
    digits = re.sub(r"\D", "", text)
    if len(digits) < 8:
        return None
    if text.startswith("+"):
        number = _resolve(text, None)
    else:
        # National format first; then "country code without the plus" (e.g. 5511...).
        number = _resolve(text, default_region) or _resolve("+" + digits.lstrip("0"), None)
    if number is None:
        return None
    return phonenumbers.format_number(number, PhoneNumberFormat.E164)
