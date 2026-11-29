"""One email normalisation for every path (register, login, CLI, MCP, migration)."""

from __future__ import annotations

import re
import unicodedata

MAX_EMAIL_LENGTH = 254
# Deliberately simple: one "@", a non-empty local part, a dotted domain (or localhost
# for local development), no whitespace. Deliverability is not checked (no email sent).
_EMAIL = re.compile(r"^[^@\s]{1,64}@(?:[^@\s.]+\.)+[^@\s.]{2,}$|^[^@\s]{1,64}@localhost$")


class InvalidEmailError(ValueError):
    pass


def normalise_email(raw: str) -> str:
    """Trim, Unicode NFKC, lower-case the whole address; then validate."""
    email = unicodedata.normalize("NFKC", raw).strip().lower()
    if len(email) > MAX_EMAIL_LENGTH or not _EMAIL.fullmatch(email):
        raise InvalidEmailError("Enter a valid email address.")
    return email
