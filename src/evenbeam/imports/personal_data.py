"""Personal data and secrets in recorded traffic."""

import re
from collections import Counter
from typing import Any, ClassVar


class PersonalData:
    """Counts what looks like personal data or a secret, so a person decides
    before live answers become a dataset. It finds common forms only: a clean
    report does not prove that a text has no personal data."""

    PATTERNS: ClassVar[dict[str, re.Pattern[str]]] = {
        "e-mail": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
        "IBAN": re.compile(
            r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b"
        ),
        "secret key": re.compile(
            r"\b(?:sk|gsk|ghp|gho|xox[abp]|AKIA|AIza)[-_]?[A-Za-z0-9_-]{16,}"
        ),
    }
    DIGITS: ClassVar[re.Pattern[str]] = re.compile(
        r"(?<![\w.])\+?\d[\d ()-]{8,22}\d(?!\w)"
    )

    @classmethod
    def count(cls, values: list[Any]) -> dict[str, int]:
        """Kind -> how many texts have it."""
        found: Counter[str] = Counter()
        for value in values:
            found.update(cls.kinds(str(value)))
        return dict(sorted(found.items()))

    @classmethod
    def kinds(cls, text: str) -> set[str]:
        kinds = {name for name, form in cls.PATTERNS.items() if form.search(text)}
        rest = cls.PATTERNS["IBAN"].sub(" ", text)
        for match in cls.DIGITS.finditer(rest):
            if kind := cls._number(match[0]):
                kinds.add(kind)
        return kinds

    @classmethod
    def _number(cls, text: str) -> str | None:
        digits = re.sub(r"\D", "", text)
        if cls._is_identity(digits):
            return "identity number"
        if 13 <= len(digits) <= 19 and cls._luhn(digits):
            return "card number"
        if text.startswith("+") or re.match(r"0\d{10}$", digits):
            return "phone number"
        return None

    @staticmethod
    def _is_identity(digits: str) -> bool:
        """A Turkish identity number, with its two check digits."""
        if len(digits) != 11 or digits[0] == "0":
            return False
        d = [int(digit) for digit in digits]
        tenth = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
        return d[9] == tenth and d[10] == sum(d[:10]) % 10

    @staticmethod
    def _luhn(digits: str) -> bool:
        total = 0
        for place, digit in enumerate(reversed(digits)):
            value = int(digit) * (2 if place % 2 else 1)
            total += value - 9 if value > 9 else value
        return total % 10 == 0
