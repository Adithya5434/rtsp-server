"""Multicast: one sender per stream, received by every viewer in a group."""
import asyncio
import secrets
import socket
from ipaddress import ip_address

from .player import play
from .rtp import RTPSender
from .session import AUDIO, VIDEO, Session, Track
from .stream import Stream
from .udp import grow_send_buffer


async def _open_pair(interface: str | None, ttl: int) -> tuple:
    """Sockets that send RTP and RTCP to a group."""
    loop = asyncio.get_running_loop()
    transports = []
    for _ in range(2):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("0.0.0.0", 0))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, ttl)
            if interface:              # which network card to send from
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(interface))
            grow_send_buffer(sock)
            sock.setblocking(False)
            transport, _protocol = await loop.create_datagram_endpoint(
                asyncio.DatagramProtocol, sock=sock)
        except OSError:
            sock.close()
            for transport in transports:
                transport.close()
            raise
        transports.append(transport)
    return tuple(transports)


class Broadcast:
    """A stream's shared sender, and the viewer sessions listening to it."""

    def __init__(self, stream: Stream, ttl: int):
        self.ttl = ttl
        # A random group and port in the range kept for local use
        self.address = f"239.255.{secrets.randbelow(256)}.{1 + secrets.randbelow(254)}"
        self.port = 20000 + 4 * secrets.randbelow(2500)
        self.session = Session(stream, writer=None)    # plays like a viewer does
        self.listeners = set()         # viewer sessions that sent PLAY

    @classmethod
    async def create(cls, stream: Stream, host: str) -> "Broadcast":
        address = ip_address(socket.gethostbyname(host or "0.0.0.0"))
        # TTL 0 keeps packets on this computer, so a server that only listens
        # locally does not send video to the network. TTL 1 reaches the LAN.
        ttl = 0 if address.is_loopback else 1
        interface = None if address.is_loopback or address.is_unspecified else str(address)
        broadcast = cls(stream, ttl)
        numbers = [VIDEO, AUDIO] if stream.has_audio else [VIDEO]
        try:
            for number in numbers:
                if number == AUDIO:
                    rtp = RTPSender(stream.audio.payload_type, stream.audio.sample_rate)
                else:
                    rtp = RTPSender(stream.format.PAYLOAD_TYPE)
                port = broadcast.port_of(number)
                broadcast.session.tracks[number] = Track(
                    None, rtp, udp=await _open_pair(interface, ttl),
                    address=(broadcast.address, port),
                    rtcp_address=(broadcast.address, port + 1))
        except OSError:
            broadcast.close()
            raise
        return broadcast

    def port_of(self, number: int) -> int:
        return self.port + 2 * number  # video, then audio

    def join(self, viewer: Session) -> None:
        """Start sending if this is the first listener."""
        self.listeners.add(viewer)
        for track in self.session.tracks.values():
            track.next_report = 0.0    # so a newcomer can sync soon
        if self.session.task is None or self.session.task.done():
            self.session.task = asyncio.create_task(play(self.session))

    def leave(self, viewer: Session) -> None:
        """Stop sending if nobody is listening any more."""
        self.listeners.discard(viewer)
        if not self.listeners and self.session.task:
            self.session.task.cancel()
            self.session.task = None

    def close(self) -> None:
        self.listeners.clear()
        self.session.close()
