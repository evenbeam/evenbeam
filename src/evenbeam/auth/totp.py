"""Codes of an authenticator app (RFC 6238: SHA-1, 6 digits, 30 seconds)."""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import ClassVar
from urllib.parse import quote, urlencode


class Totp:
    STEP_S: ClassVar[int] = 30
    DIGITS: ClassVar[int] = 6
    # The clock of a phone can be one step off.
    DRIFT: ClassVar[int] = 1
    ISSUER: ClassVar[str] = "Evenbeam"

    @staticmethod
    def new_secret() -> str:
        """160 bits, as the RFC recommends."""
        return base64.b32encode(secrets.token_bytes(20)).decode("ascii")

    @classmethod
    def address(cls, secret: str, username: str) -> str:
        """What the QR code says."""
        label = quote(f"{cls.ISSUER}:{username}")
        return f"otpauth://totp/{label}?{urlencode({'secret': secret, 'issuer': cls.ISSUER})}"

    @classmethod
    def code(cls, secret: str, step: int) -> str:
        digest = hmac.new(
            base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1
        ).digest()
        start = digest[-1] & 0x0F
        number = struct.unpack(">I", digest[start : start + 4])[0] & 0x7FFFFFFF
        return str(number % 10**cls.DIGITS).zfill(cls.DIGITS)

    @classmethod
    def now(cls) -> int:
        return int(time.time()) // cls.STEP_S

    @classmethod
    def step_of(cls, secret: str, code: str, after: int) -> int | None:
        """The step of a right code; None: wrong, or not newer than ``after``.
        One code works one time."""
        now = cls.now()
        for step in range(now - cls.DRIFT, now + cls.DRIFT + 1):
            same = hmac.compare_digest(cls.code(secret, step).encode(), code.encode())
            if same and step > after:
                return step
        return None
