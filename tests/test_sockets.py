import asyncio
import socket

import pytest

import samples
from conftest import wait_for

from rtsp_server.udp import _bind_pair, open_udp


def test_rtp_socket_has_a_larger_send_buffer():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as plain:
        default = plain.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
    rtp, rtcp, _port = _bind_pair("127.0.0.1")
    with rtp, rtcp:
        assert rtp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) > default


def test_viewer_connection_sends_without_delay(make_server, connect):
    server = make_server()
    server.add_stream("/live", codec="h264")
    connect(server, "/live").request("OPTIONS")
    (writer,) = server._writers
    accepted = writer.get_extra_info("socket")
    assert accepted.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)


@pytest.mark.parametrize("fail_on", [1, 2])
def test_udp_ports_are_freed_if_opening_fails(fail_on):
    used = []

    async def open_and_fail():
        loop = asyncio.get_running_loop()
        real = loop.create_datagram_endpoint

        async def endpoint(protocol, sock):
            used.append(sock)
            if len(used) == fail_on:
                raise OSError("forced")
            return await real(protocol, sock=sock)

        loop.create_datagram_endpoint = endpoint
        with pytest.raises(OSError, match="forced"):
            await open_udp("127.0.0.1", "127.0.0.1", lambda: None)
        await asyncio.sleep(0.1)       # the transports close in their own time
        assert [sock.fileno() for sock in used] == [-1] * fail_on

    asyncio.run(open_and_fail())


def test_udp_over_ipv6(make_server):
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        pytest.skip("this computer has no IPv6")
    server = make_server(host="::1")
    stream = server.add_stream("/live", codec="h264")
    stream.send_frame(samples.annexb(samples.h264_frames(1)[0]))
    wait_for(lambda: stream.ready)
    url = f"rtsp://[::1]:{server.port}/live"
    with socket.create_connection(("::1", server.port), 5) as rtsp, \
            socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as video:
        video.bind(("::1", 0))
        video.settimeout(5)
        port = video.getsockname()[1]

        def request(method, path="", headers=""):
            rtsp.sendall(f"{method} {url}{path} RTSP/1.0\r\nCSeq: 1\r\n{headers}\r\n".encode())
            return rtsp.recv(4096).decode()

        description = request("DESCRIBE")
        assert "o=- 0 0 IN IP6 ::1" in description and "c=IN IP6 ::" in description
        reply = request("SETUP", "/trackID=0",
                        f"Transport: RTP/AVP;unicast;client_port={port}-{port + 1}\r\n")
        session = reply.split("Session: ")[1].split(";")[0]
        assert " 200 " in request("PLAY", headers=f"Session: {session}\r\n")
        wait_for(lambda: stream.viewers == 1)
        stream.send_frame(samples.annexb(samples.h264_frames(1)[0]))
        assert video.recv(2048)[0] == 0x80         # an RTP packet
