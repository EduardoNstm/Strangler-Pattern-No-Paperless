"""Network isolation applied only by the SEARCH integration runner."""

from __future__ import annotations

import socket

import pytest


@pytest.fixture(autouse=True)
def search_network_guard(monkeypatch, settings):
    """HTTP mocks stay usable; only the disposable PostgreSQL port may connect."""
    database = settings.DATABASES["default"]
    host = database["HOST"]
    port = int(database["PORT"])
    resolve = socket.getaddrinfo
    addresses = {info[4][0] for info in resolve(host, port, type=socket.SOCK_STREAM)}
    addresses.add(host)
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def checked_address(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6} and (
            address[0] not in addresses or address[1] != port
        ):
            raise AssertionError("Unexpected network connection in SEARCH tests.")

    def guarded_connect(sock, address):
        checked_address(sock, address)
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        checked_address(sock, address)
        return connect_ex(sock, address)

    def guarded_resolve(name, service, *args, **kwargs):
        if name not in addresses:
            raise AssertionError("Unexpected DNS lookup in SEARCH tests.")
        return resolve(name, service, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
