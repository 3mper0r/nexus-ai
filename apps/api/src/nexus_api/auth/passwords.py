"""Password policy and Argon2id hashing (ADR 0031).

* 12 to 128 characters, no composition rules (NIST SP 800-63B); rejected when it is a
  well-known password or a single repeated character.
* Argon2id, t=3, m=32 MiB, p=1 (about 60 ms here, spike M5-S1). Hashing runs in a
  worker thread behind a semaphore, so concurrent logins cannot exhaust memory.
* ``verify`` always does one full verification, also for unknown accounts (a dummy
  hash), so response time does not reveal whether an email is registered.
"""

from __future__ import annotations

import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128

_COMMON = frozenset(
    {
        "123456789012",
        "1234567890123",
        "12345678901234",
        "password1234",
        "password12345",
        "passwordpassword",
        "qwertyuiopasdf",
        "qwertyuiop12",
        "qwerty123456",
        "123qweasdzxc",
        "1q2w3e4r5t6y",
        "iloveyou1234",
        "letmein12345",
        "welcome12345",
        "administrator",
        "adminadmin12",
        "changeme1234",
        "abc123456789",
        "aaaaaaaaaaaa",
        "111111111111",
        "000000000000",
        "football1234",
        "monkey123456",
        "dragon123456",
        "sunshine1234",
        "princess1234",
        "superman1234",
        "trustno1trustno1",
        "correcthorsebatterystaple",
        "correct horse battery staple",
        "passw0rd1234",
        "p@ssw0rd1234",
        "zaq12wsxcde3",
        "asdfghjkl123",
        "nexusnexusnexus",
    }
)


class WeakPasswordError(ValueError):
    pass


def check_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Use at most {MAX_PASSWORD_LENGTH} characters.")
    if password.casefold() in _COMMON or len(set(password)) == 1:
        raise WeakPasswordError("This password is too common. Choose another one.")


class Passwords:
    def __init__(self, *, concurrency: int, time_cost: int = 3, memory_kib: int = 32_768) -> None:
        self._hasher = PasswordHasher(time_cost=time_cost, memory_cost=memory_kib, parallelism=1)
        self._slots = asyncio.Semaphore(concurrency)
        self._dummy = self._hasher.hash("dummy password for unknown accounts")

    async def hash(self, password: str) -> str:
        async with self._slots:
            return await asyncio.to_thread(self._hasher.hash, password)

    async def verify(self, stored: str | None, password: str) -> bool:
        """Constant work whether or not ``stored`` exists."""
        target = stored or self._dummy
        async with self._slots:
            try:
                ok = await asyncio.to_thread(self._hasher.verify, target, password)
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                return False
        return bool(ok) and stored is not None

    def needs_rehash(self, stored: str) -> bool:
        return self._hasher.check_needs_rehash(stored)
