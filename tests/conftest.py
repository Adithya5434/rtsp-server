import gc
import logging
import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from rtsp_client import Client  # noqa: E402
from rtsp_server import RTSPServer  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(condition, timeout: float = 5, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.005)


def add_file(server: RTSPServer, path: str, file: str, codec: str | None = None,
             multicast: bool = False, **options):
    """A stream that serves a file; nothing is left behind if the file is refused."""
    stream = server.add_stream(path, codec, multicast=multicast)
    try:
        stream.set_file(file, **options)
    except BaseException:
        server.remove_stream(path)
        raise
    return stream


@pytest.fixture(autouse=True)
def collect_garbage():
    """Run clean-up now, so a "left open" warning lands on the test that caused it."""
    yield
    gc.collect()


@pytest.fixture(autouse=True)
def no_server_errors(collect_garbage, caplog):
    """Any error the server or asyncio logs fails the test."""
    caplog.set_level(logging.WARNING)
    yield
    bad = [record for when in ("setup", "call", "teardown")
           for record in caplog.get_records(when) if record.levelno >= logging.ERROR]
    assert not bad, "errors were logged:\n" + "\n".join(
        f"{r.name}: {r.getMessage()}\n{r.exc_text or ''}" for r in bad)


@pytest.fixture
def make_server():
    """Build a server; it is stopped when the test ends."""
    servers = []

    def make(start: bool = True, **options) -> RTSPServer:
        options.setdefault("port", free_port())
        server = RTSPServer(**options)
        servers.append(server)
        if start:
            server.start()
        return server

    yield make
    for server in servers:
        server.stop()


@pytest.fixture
def connect():
    """Open clients; they are closed when the test ends."""
    clients = []

    def make(server: RTSPServer, path: str, **options) -> Client:
        client = Client(server.port, path, **options)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


@pytest.fixture
def write(tmp_path):
    """Write bytes to a named temporary file and return its path as text."""
    def make(name: str, data: bytes) -> str:
        path = tmp_path / name
        path.write_bytes(data)
        return str(path)
    return make
