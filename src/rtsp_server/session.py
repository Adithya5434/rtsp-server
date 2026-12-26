import asyncio
import secrets
import struct
import time
from dataclasses import dataclass, field

from .rtp import RTPSender
from .stream import Stream

VIDEO, AUDIO = 0, 1                   # track numbers, as in "trackID=1"
REPORT_INTERVAL = 5                   # seconds between RTCP sender reports


@dataclass(eq=False)
class Track:
    """One track a viewer has set up: its transport and its RTP numbering."""
    writer: asyncio.StreamWriter      # the viewer's RTSP connection
    rtp: RTPSender
    channels: tuple[int, int] | None = None    # set for TCP
    udp: tuple | None = None                   # set for UDP: (rtp, rtcp) sockets
    address: tuple[str, int] | None = None     # set for UDP: where to send media
    rtcp_address: tuple[str, int] | None = None   # set for UDP: where to send reports
    base: int = field(default_factory=lambda: secrets.randbits(32))  # first timestamp
    next_report: float = 0.0

    def timestamp(self, seconds: float) -> int:
        """This track's RTP timestamp for a moment on the session's clock."""
        return (self.base + round(seconds * self.rtp.clock)) & 0xFFFFFFFF

    def send(self, packet: bytes) -> None:
        if self.udp:
            self.udp[0].sendto(packet, self.address)
        elif not self.writer.is_closing():   # the viewer may just have left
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
        elif not self.writer.is_closing():   # second interleaved channel
            prefix = struct.pack("!cBH", b"$", self.channels[1], len(report))
            self.writer.write(prefix + report)

    def close(self) -> None:
        for transport in self.udp or ():
            # close() waits for a packet still being sent, and on Windows that
            # can leave the socket open for good
            transport.abort()


@dataclass(eq=False)                  # eq=False lets a session be stored in a set
class Session:
    stream: Stream
    writer: asyncio.StreamWriter      # the viewer's RTSP connection
    tracks: dict[int, Track] = field(default_factory=dict)
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    state: str = "ready"
    # A multicast viewer has no tracks of its own: it listens to the stream's
    broadcast: object | None = None
    multicast_tracks: set[int] = field(default_factory=set)
    position: int = 0                  # next video frame in the file
    audio_position: int = 0            # next audio frame in the file
    # Both tracks are timed against one clock, in seconds. It never goes back.
    clock: float = 0.0
    origin: float = 0.0                # clock value where this pass of the file began
    played: float = 0.0                # position told to the player; a seek changes it
    task: asyncio.Task | None = None
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=150))
    need_keyframe: bool = True
    last_seen: float = field(default_factory=time.monotonic)
    blocked_since: float | None = None    # waiting for the viewer to read

    def touch(self) -> None:
        """The viewer showed a sign of life."""
        self.last_seen = time.monotonic()

    def advance(self, clock: float) -> None:
        self.played += clock - self.clock
        self.clock = clock

    def seek(self, start: float) -> None:
        """Jump to a time in the file, backing up to the keyframe before it."""
        stream = self.stream
        loops, offset = divmod(start, stream.duration)   # looped files wrap round
        self.position = stream.keyframe_at(offset)
        time_in_file = stream.shown_at(self.position)
        if stream.audio:               # first audio frame at or after the picture
            self.audio_position = stream.audio.index_at(time_in_file)
        self.origin = self.clock - time_in_file
        self.played = loops * stream.duration + time_in_file

    async def flush(self) -> None:
        if any(not track.udp for track in self.tracks.values()):
            self.blocked_since = time.monotonic()
            try:
                await self.writer.drain()
            finally:
                self.blocked_since = None

    def close(self) -> None:
        if self.task:
            self.task.cancel()
        for track in self.tracks.values():
            track.close()
