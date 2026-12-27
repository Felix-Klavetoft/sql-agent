import socket

import pytest

from tests import no_network


def test_a_connection_to_another_machine_is_stopped() -> None:
    with (
        socket.socket() as sock,
        pytest.raises(no_network.NetworkBlockedError, match="not this machine"),
    ):
        sock.connect(("192.0.2.1", 443))

    no_network.violations.clear()


def test_a_name_lookup_is_stopped() -> None:
    with pytest.raises(no_network.NetworkBlockedError, match="name lookup"):
        socket.getaddrinfo("api.example.com", 443)

    no_network.violations.clear()


def test_a_server_that_the_test_itself_starts_can_be_reached() -> None:
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_connection(server.getsockname()) as client,
    ):
        assert client.getpeername() == server.getsockname()
