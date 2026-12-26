"""Multicast: one sender that every viewer in the group receives."""
import re
import socket
import struct

import pytest

import depacketize
import samples
from conftest import wait_for
from rtsp_client import parse_rtp

FRAMES = samples.h264_frames(100, 10)


@pytest.fixture
def server(make_server, write):
    server = make_server()
    video = write("v.h264", samples.annexb([n for f in FRAMES for n in f]))
    server.add_stream("/m", file=video, fps=50, multicast=True, audio=write("a.al", samples.filler(16000)))
    server.add_stream("/plain", file=video, fps=50)
    return server


def join(connect, server, tracks=(0,)):
    client = connect(server, "/m")
    client.describe()
    details = {}
    for track in tracks:
        reply = client.request("SETUP", f"{client.url}/trackID={track}", {"Transport": "RTP/AVP;multicast"})
        assert reply.status == 200
        client.session = reply.headers["Session"].split(";")[0]
        found = re.fullmatch(r"RTP/AVP;multicast;destination=(239\.255\.\d+\.\d+);port=(\d+)-(\d+);ttl=(\d+)",
                             reply.headers["Transport"])
        address, first, second, ttl = found.groups()
        assert int(second) == int(first) + 1 and int(ttl) == 0, "a local server must not reach the network"
        details[track] = (address, int(first))
    return client, details


@pytest.fixture
def listen():
    sockets = []

    def make(address, port):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        sock.bind(("", port))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        struct.pack("4s4s", socket.inet_aton(address), bytes(4)))
        sock.settimeout(2)
        sockets.append(sock)
        return sock

    yield make
    for sock in sockets:
        sock.close()


def receive_frames(sock, count):
    packets = []
    while sum(p.marker for p in packets) < count:
        packets.append(parse_rtp(sock.recv(65536), 0))
    return packets


def test_both_viewers_get_one_copy(server, connect, listen):
    first, details = join(connect, server)
    second, other = join(connect, server)
    assert details == other
    sock = listen(*details[0])
    first.play()
    second.play()
    packets = receive_frames(sock, 30)
    sequences = [p.sequence for p in packets]
    assert sequences == [(sequences[0] + i) & 0xFFFF for i in range(len(sequences))], "duplicated or lost"
    assert server.streams["/m"].viewers == 2
    nals = [depacketize.h264_nals(f) for f in depacketize.frames_by_marker(packets)]
    assert all(f in FRAMES for f in nals[1:])


def test_two_tracks_get_their_own_ports(server, connect):
    client, details = join(connect, server, tracks=(0, 1))
    assert details[0][0] == details[1][0] and details[1][1] == details[0][1] + 2
    info = client.play("npt=1.0-").headers
    assert info["Range"].startswith("npt=0."), "one multicast viewer must not seek for all"
    assert info["RTP-Info"].count("url=") == 2


def test_pause_of_one_leaves_the_others(server, connect, listen):
    first, details = join(connect, server)
    second, _ = join(connect, server)
    sock = listen(*details[0])
    first.play()
    second.play()
    receive_frames(sock, 5)
    assert first.request("PAUSE").status == 200
    receive_frames(sock, 20)           # still flowing for the second
    assert second.request("PAUSE").status == 200
    sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        for _ in range(10000):
            sock.recv(65536)


def test_the_sender_goes_when_the_last_viewer_leaves(server, connect):
    first, _ = join(connect, server)
    second, _ = join(connect, server)
    stream = server.streams["/m"]
    first.play()
    assert first.request("TEARDOWN").status == 200
    assert stream._broadcast is not None
    second.close()
    wait_for(lambda: stream._broadcast is None and not server.sessions)
    again, _ = join(connect, server)
    again.play()
    assert stream._broadcast is not None


def test_unicast_still_works_on_a_multicast_stream(server, connect):
    client = connect(server, "/m")
    client.open()
    client.play()
    assert client.pump(2, until=lambda: client.packets)


def test_transports_cannot_be_mixed(server, connect):
    client = connect(server, "/m")
    assert client.setup(0, "tcp").status == 200
    reply = client.request("SETUP", client.url + "/trackID=1", {"Transport": "RTP/AVP;multicast"})
    assert reply.status == 461
    other, _ = join(connect, server)
    assert other.setup(1, "tcp").status == 461


def test_multicast_is_off_unless_asked(server, connect):
    client = connect(server, "/plain")
    reply = client.request("SETUP", client.url + "/trackID=0", {"Transport": "RTP/AVP;multicast"})
    assert reply.status == 461
