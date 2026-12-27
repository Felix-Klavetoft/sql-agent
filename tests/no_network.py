from __future__ import annotations

import ipaddress
import socket
import sys
from typing import TYPE_CHECKING, NoReturn, cast

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

if sys.platform == "win32":
    from asyncio import windows_events

INET_ADDRESS_PARTS = 2
owned_ports: set[int] = set()
owned_paths: set[str] = set()
violations: list[str] = []
current_test = ["outside a test"]


class NetworkBlockedError(RuntimeError):
    def __init__(self, target: str, reason: str) -> None:
        super().__init__(
            f"no_network: {current_test[0]} tried to reach {target}, {reason}. "
            "Tests run without network and without calls to language models. "
            "Replace the call with a fake, or start the server inside the test.",
        )


def as_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return None


def is_loopback(host: str) -> bool:
    address = as_ip(host)
    return host == "localhost" or (address is not None and address.is_loopback)


def block(target: str, reason: str) -> NoReturn:
    error = NetworkBlockedError(target, reason)
    violations.append(str(error))
    raise error


def is_unix_socket(family: int) -> bool:
    return family == getattr(socket, "AF_UNIX", None)


def check_address(family: int, address: object) -> None:
    if is_unix_socket(family):
        path = as_text(address)
        if path not in owned_paths:
            block(path, "a socket file this test process did not open")
        return
    if not isinstance(address, tuple):
        block(repr(address), "an address that cannot be checked")
    parts = cast("tuple[object, ...]", address)
    if len(parts) < INET_ADDRESS_PARTS:
        block(repr(parts), "an address that cannot be checked")
    host = as_text(parts[0])
    port = parts[1]
    if not is_loopback(host):
        block(f"{host}:{port}", "which is not this machine")
    if port not in owned_ports:
        block(f"{host}:{port}", "a local port this test process did not open")


def check_socket_call(sock: socket.socket, address: object, /) -> None:
    check_address(sock.family, address)


def check_sendto(sock: socket.socket, _data: object, /, *rest: object) -> None:
    check_address(sock.family, rest[-1])


def check_lookup(host: object, *_rest: object, **_options: object) -> None:
    if host is None:
        return
    name = as_text(host)
    if name != "localhost" and as_ip(name) is None:
        block(name, "which needs a name lookup")


def check_proactor_connect(
    self: object,
    conn: socket.socket,
    address: object,
) -> None:
    del self
    check_address(conn.family, address)


def record_bind(sock: socket.socket, address: object, /) -> None:
    if is_unix_socket(sock.family):
        owned_paths.add(as_text(address))
    else:
        owned_ports.add(int(sock.getsockname()[1]))


def guarded[**P, R](
    original: Callable[P, R], check: Callable[P, None],
) -> Callable[P, R]:
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        check(*args, **kwargs)
        return original(*args, **kwargs)

    return wrapper


def recorded[**P, R](
    original: Callable[P, R], record: Callable[P, None],
) -> Callable[P, R]:
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        result = original(*args, **kwargs)
        record(*args, **kwargs)
        return result

    return wrapper


def install() -> None:
    socket.socket.bind = recorded(socket.socket.bind, record_bind)
    socket.socket.connect = guarded(socket.socket.connect, check_socket_call)
    socket.socket.connect_ex = guarded(socket.socket.connect_ex, check_socket_call)
    socket.socket.sendto = guarded(socket.socket.sendto, check_sendto)
    socket.getaddrinfo = guarded(socket.getaddrinfo, check_lookup)
    socket.gethostbyname = guarded(socket.gethostbyname, check_lookup)
    socket.gethostbyname_ex = guarded(socket.gethostbyname_ex, check_lookup)
    if sys.platform == "win32":
        proactor = windows_events.IocpProactor
        proactor.connect = guarded(proactor.connect, check_proactor_connect)


def pytest_configure() -> None:
    install()


def pytest_runtest_logstart(nodeid: str) -> None:
    current_test[0] = nodeid
    violations.clear()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport() -> Generator[
    None,
    pytest.TestReport,
    pytest.TestReport,
]:
    report = yield
    if report.when == "call" and report.passed and violations:
        report.outcome = "failed"
        report.longrepr = "\n".join(violations)
    return report
