import asyncio
import secrets
import struct
import time
from dataclasses import dataclass, field

from .rtp import RTPSender
from .stream import Stream

REPORT_INTERVAL = 5                   # seconds between RTCP sender reports


@dataclass(eq=False)                  # eq=False lets a session be stored in a set
class Session:
    stream: Stream
    writer: asyncio.StreamWriter      # the viewer's RTSP connection
    channels: tuple[int, int] | None = None    # set for TCP
    udp: tuple | None = None                   # set for UDP: (rtp, rtcp) sockets
    address: tuple[str, int] | None = None     # set for UDP: where to send video
    rtcp_address: tuple[str, int] | None = None   # set for UDP: where to send reports
    next_report: float = 0.0
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    state: str = "ready"
    rtp: RTPSender = field(default_factory=RTPSender)
    timestamp: int = field(default_factory=lambda: secrets.randbits(32))
    position: int = 0                  # next frame in the file
    played: float = 0.0                # seconds of video so far; never goes back
    task: asyncio.Task | None = None
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=50))
    need_keyframe: bool = True
    last_seen: float = field(default_factory=time.monotonic)

    def touch(self) -> None:
        """The viewer showed a sign of life."""
        self.last_seen = time.monotonic()

    def seek(self, start: float) -> None:
        """Jump to a time in the file, backing up to the keyframe before it."""
        stream = self.stream
        loops, offset = divmod(start, stream.duration)   # looped files wrap round
        self.position = stream.keyframe_before(int(offset * stream.fps + 1e-6))
        self.played = loops * stream.duration + self.position / stream.fps

    def send(self, packet: bytes) -> None:
        if self.udp:
            self.udp[0].sendto(packet, self.address)
        else:
            prefix = struct.pack("!cBH", b"$", self.channels[0], len(packet))
            self.writer.write(prefix + packet)

    def report_if_due(self) -> None:
        """Send an RTCP sender report every few seconds."""
        now = time.monotonic()
        if now < self.next_report:
            return
        self.next_report = now + REPORT_INTERVAL
        report = self.rtp.report()
        if self.udp:
            self.udp[1].sendto(report, self.rtcp_address)
        else:                          # second interleaved channel
            prefix = struct.pack("!cBH", b"$", self.channels[1], len(report))
            self.writer.write(prefix + report)

    async def flush(self) -> None:
        if not self.udp:
            await self.writer.drain()

    def close(self) -> None:
        if self.task:
            self.task.cancel()
        for transport in self.udp or ():
            transport.close()
