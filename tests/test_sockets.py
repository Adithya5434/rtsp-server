import asyncio
import socket

import pytest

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
