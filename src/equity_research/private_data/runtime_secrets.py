"""Runtime-only credential handling.

Credentials are read from the process environment when they are needed. They are never
stored in configuration, never accepted as command-line arguments, and never rendered by
``repr``/``str``/formatting, so they cannot leak into logs, exception messages,
manifests or debug output by accident. ``redact_url`` and ``redact_text`` remove secrets
from anything that must be recorded, such as a request URL in a retrieval manifest.

This module does not read any real credential by itself, and nothing in the repository
contains one. Authorization to analyze licensed data with an AI tool does not extend to
credentials: secrets are never pasted into prompts or AI conversations.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final, NoReturn
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

REDACTED: Final = "REDACTED"

SECRET_QUERY_PARAMETERS: Final = frozenset(
    {"api_key", "apikey", "api-key", "key", "token", "access_token", "auth", "secret"}
)
"""Query parameter names (case-insensitive) whose values are always redacted."""


class MissingCredentialError(RuntimeError):
    """A required credential is absent. The message names the variable, never a value."""


class SecretValue:
    """A secret that refuses to render itself.

    ``repr``, ``str`` and ``format`` return a redacted marker. Pickling and equality
    against plain strings are disabled to avoid accidental persistence or comparison
    leaks. Use ``reveal()`` only at the point of use (for example, building a request).
    """

    __slots__ = ("_name", "_value")

    def __init__(self, name: str, value: str) -> None:
        self._name = name
        self._value = value

    @property
    def name(self) -> str:
        return self._name

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"SecretValue({self._name}=<{REDACTED}>)"

    __str__ = __repr__

    def __format__(self, format_spec: str) -> str:
        return repr(self)

    def __eq__(self, other: object) -> bool:
        return NotImplemented

    def __hash__(self) -> int:
        return hash((SecretValue, self._name))

    def __reduce__(self) -> NoReturn:
        raise TypeError("SecretValue cannot be pickled or serialized")


def load_secret(env: Mapping[str, str], name: str) -> SecretValue:
    """Read a required credential from ``env`` (normally ``os.environ``).

    Raises ``MissingCredentialError`` if the variable is unset, empty or whitespace.
    """
    value = env.get(name)
    if value is None or not value.strip():
        raise MissingCredentialError(
            f"required credential {name} is not set in the environment. "
            f"Supply it at runtime (see docs/private_data_management.md); never commit it."
        )
    return SecretValue(name, value.strip())


def redact_url(url: str, secret_parameters: Iterable[str] = SECRET_QUERY_PARAMETERS) -> str:
    """``url`` with userinfo and secret query-parameter values replaced by a marker."""
    names = {name.casefold() for name in secret_parameters}
    parts = urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"{REDACTED}@{netloc.rsplit('@', 1)[1]}"
    query = urlencode(
        [
            (key, REDACTED if key.casefold() in names else value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
        ],
        safe=REDACTED,
    )
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def redact_text(text: str, secrets: Iterable[SecretValue]) -> str:
    """``text`` with every occurrence of each secret's value replaced by a marker.

    The raw value and its URL-encoded forms are replaced (an exception message may quote
    a request URL), longest first so that a secret that is a prefix of another cannot
    leave part of the longer one behind. Only the listed values are removed: this is
    not general-purpose secret detection.
    """
    replacements: dict[str, str] = {}
    for secret in secrets:
        value = secret.reveal()
        if value:
            marker = f"<{secret.name}:{REDACTED}>"
            for form in (value, quote(value, safe=""), quote_plus(value)):
                replacements.setdefault(form, marker)
    for form in sorted(replacements, key=len, reverse=True):
        text = text.replace(form, replacements[form])
    return text
