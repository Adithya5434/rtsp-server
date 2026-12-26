"""Viewers that stop reading, and limits on connections and sessions."""
import socket
import threading
import time

import pytest

import samples
from conftest import add_file, wait_for

FRAMES = samples.h264_frames(20, gop=10)
BIG = [n + b"\x55" * 200_000 if n[0] & 31 in (1, 5) else n for n in FRAMES[0]]
UDP = "RTP/AVP;unicast;client_port=5000-5001"
TCP = "RTP/AVP/TCP;unicast;interleaved=0-1"


class Raw:
    """A client that reads only when asked to."""

    def __init__(self, server, path="/live"):
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.socket.settimeout(5)
        self.socket.connect(("127.0.0.1", server.port))
        self.url = f"rtsp://127.0.0.1:{server.port}{path}"
        self.cseq = 0

    def send(self, method, track="", **headers):
        self.cseq += 1
        lines = [f"{method} {self.url}{track} RTSP/1.0", f"CSeq: {self.cseq}"]
        lines += [f"{name}: {value}" for name, value in headers.items()]
        self.socket.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())

    def request(self, method, track="", **headers):
        self.send(method, track, **headers)
        return self.socket.recv(4096).decode()

    def setup(self, transport=TCP, track="/trackID=0", **headers):
        reply = self.request("SETUP", track, Transport=transport, **headers)
        status = int(reply.split()[1])
        session = reply.split("Session: ")[1].split(";")[0] if status == 200 else None
        return status, session

    def closed_by_server(self):
        try:
            while self.socket.recv(65536):
                pass
        except socket.timeout:
            return False
        except OSError:
            pass
        return True


@pytest.fixture
def raw():
    clients = []

    def make(*args, **options):
        clients.append(Raw(*args, **options))
        return clients[-1]

    yield make
    for client in clients:
        client.socket.close()


@pytest.fixture
def live(make_server):
    def make(**options):
        server = make_server(**options)
        stream = server.add_stream("/live", codec="h264")
        stream.send_frame(samples.annexb(FRAMES[0]))
        return server, stream

    return make


def stall(client, stream):
    """Play over TCP, read nothing, and send until the server cannot."""
    _, session = client.setup()
    client.send("PLAY", Session=session)
    wait_for(lambda: stream.viewers == 1)
    for _ in range(40):
        stream.send_frame(samples.annexb(BIG))
        time.sleep(0.01)


def stops(server) -> bool:
    thread = threading.Thread(target=server.stop, daemon=True)
    thread.start()
    thread.join(10)
    return not thread.is_alive()


def test_stop_with_a_viewer_that_does_not_read(live, raw):
    server, stream = live()
    stall(raw(server), stream)
    assert stops(server)


@pytest.mark.parametrize("last", [b"", b"NONSENSE\r\n\r\n"], ids=["waiting", "bad-request"])
def test_stop_with_unread_replies(live, raw, last):
    server, _ = live(username="u", password="p")
    client = raw(server)
    client.socket.settimeout(1)
    one = f"OPTIONS {client.url} RTSP/1.0\r\nCSeq: {'9' * 30000}\r\n\r\n".encode()
    try:
        client.socket.sendall(one * (3 if last else 400) + last)
    except OSError:
        pass                           # the server has stopped reading
    time.sleep(0.5)
    assert stops(server)


def test_stalled_live_viewer_is_disconnected(live, raw):
    server, stream = live(session_timeout=1)
    stall(raw(server), stream)
    deadline = time.monotonic() + 10
    while (server._writers or server.sessions) and time.monotonic() < deadline:
        stream.send_frame(samples.annexb(FRAMES[1]))    # not a keyframe
        time.sleep(0.05)
    assert not server.sessions and not server._writers


def test_silent_connection_is_closed(live, raw):
    server, _ = live(session_timeout=1)
    assert raw(server).closed_by_server()


def test_udp_viewer_sending_only_rtcp_stays_connected(live, raw):
    server, _ = live(session_timeout=1)
    client = raw(server)
    reply = client.request("SETUP", "/trackID=0", Transport=UDP)
    rtcp = int(reply.split("server_port=")[1].split("\r\n")[0].split("-")[1])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as report:
        for _ in range(12):
            report.sendto(b"report", ("127.0.0.1", rtcp))
            time.sleep(0.25)
    assert " 200 " in client.request("OPTIONS")
    assert len(server.sessions) == 1


def test_connection_limit(live, raw):
    server, _ = live(max_connections=2)
    first, second = raw(server), raw(server)
    assert " 200 " in first.request("OPTIONS")
    assert " 200 " in second.request("OPTIONS")
    assert raw(server).closed_by_server()
    first.socket.close()
    wait_for(lambda: len(server._writers) == 1)
    assert " 200 " in raw(server).request("OPTIONS")


def test_sessions_per_connection_limit(make_server, write, raw):
    server = make_server()
    add_file(server, "/av", write("v.h264", samples.annexb([n for f in FRAMES for n in f])),
             audio=write("a.aac", b"".join(map(samples.adts, samples.aac_frames(20)))))
    client = raw(server, "/av")
    sessions = [client.setup() for _ in range(5)]
    assert [status for status, _ in sessions] == [200, 200, 200, 200, 453]
    # a second track is not a new session
    status, _ = client.setup(TCP.replace("0-1", "2-3"), "/trackID=1", Session=sessions[0][1])
    assert status == 200
