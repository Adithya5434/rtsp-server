import asyncio
import socket


class _Receiver(asyncio.DatagramProtocol):
    """Listens for the viewer's RTCP reports, which show it is still alive."""

    def __init__(self, viewer_ip: str, on_data):
        self.viewer_ip = viewer_ip
        self.on_data = on_data

    def datagram_received(self, data, addr):
        if addr[0] == self.viewer_ip:
            self.on_data()

    def error_received(self, exc):
        pass                       # e.g. the viewer closed its port


def grow_send_buffer(sock: socket.socket) -> None:
    """Make room for the burst of packets a large keyframe turns into."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2 * 1024 * 1024)
    except OSError:
        pass                       # the system's own size still works


def _bind_pair(host: str, scope: int = 0) -> tuple[socket.socket, socket.socket, int]:
    """RTP uses an even port and RTCP the next one."""
    ipv6 = ":" in host
    family = socket.AF_INET6 if ipv6 else socket.AF_INET
    extra = (0, scope) if ipv6 else ()     # scope: which network card
    for _ in range(50):
        rtp = socket.socket(family, socket.SOCK_DGRAM)
        rtcp = socket.socket(family, socket.SOCK_DGRAM)
        try:
            rtp.bind((host, 0, *extra))
            port = rtp.getsockname()[1]
            if port % 2 == 0:
                rtcp.bind((host, port + 1, *extra))
                grow_send_buffer(rtp)
                return rtp, rtcp, port
        except OSError:
            pass
        rtp.close()
        rtcp.close()
    raise OSError("no free UDP port pair")


async def open_udp(host: str, viewer_ip: str, on_data, scope: int = 0):
    """Open our two UDP ports. Returns ((rtp, rtcp) transports, first port)."""
    rtp, rtcp, port = _bind_pair(host, scope)
    loop = asyncio.get_running_loop()
    transports = []
    try:
        for sock in (rtp, rtcp):
            sock.setblocking(False)
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _Receiver(viewer_ip, on_data), sock=sock
            )
            transports.append(transport)
    except BaseException:
        for transport in transports:
            transport.abort()
        for sock in (rtp, rtcp)[len(transports):]:   # not yet a transport's
            sock.close()
        raise
    return tuple(transports), port
