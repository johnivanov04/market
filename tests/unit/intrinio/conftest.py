"""Every Intrinio test runs with in-process network access disabled.

Any attempt to resolve a host or open a socket fails the test, so no test can reach
Intrinio (or anything else) even by mistake.
"""

import socket

import pytest

from support.synthetic_intrinio import NetworkAccessError


def _refuse(*args: object, **kwargs: object) -> object:
    raise NetworkAccessError("network access attempted in a test")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", _refuse)
    monkeypatch.setattr(socket, "create_connection", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    monkeypatch.delenv("INTRINIO_API_KEY", raising=False)
