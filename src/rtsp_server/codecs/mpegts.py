"""MPEG transport streams: video and sound already bundled together (RFC 2250).

A transport stream is a row of 188-byte packets. Whole packets go into RTP,
so sending needs no library. PyAV is used to find the timing in a file.
It offers the names h264.py does; here a "NAL unit" is one RTP payload.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass

from ..store import Slices, map_file

NAME = "MPEG-TS"
PAYLOAD_TYPE = 33                      # fixed number for transport streams
PARAMETER_SETS = ()                    # the stream carries its own settings
MARKS_FRAMES = False                   # the marker bit would mean a time jump
PACKET = 188
SYNC = 0x47                            # first byte of every packet
PAYLOAD = 7 * PACKET                   # as many as fit in one RTP packet


def nal_type(payload: bytes) -> int:
    return 0


def is_keyframe(payload: bytes) -> bool:
    return True                        # a live viewer may start anywhere


def fragment(payload: bytes, size: int) -> list[bytes]:
    return [payload]


def sdp_lines(sets: list[bytes]) -> list[str]:
    return [f"a=rtpmap:{PAYLOAD_TYPE} MP2T/90000"]


def cut(data: bytes) -> list[bytes]:
    """Group whole transport packets into RTP payloads."""
    return [data[i:i + PAYLOAD] for i in range(0, len(data), PAYLOAD)]


class Live:
    """Takes transport stream bytes cut anywhere and returns RTP payloads."""

    def __init__(self):
        self._rest = b""
        self._synced = False           # do we know where the packets start?

    def __call__(self, data: bytes) -> list[bytes]:
        data = self._rest + data
        packets, at = [], 0
        while True:
            if not self._synced:
                at = data.find(SYNC, at)
                if at < 0:
                    at = len(data)
                    break
            if at + PACKET > len(data):
                break
            if not self._synced:
                # The sync byte also turns up inside packets. Believe this one
                # only if what follows it, as far as it has arrived, agrees
                if any(byte != SYNC for byte in data[at + PACKET:at + 3 * PACKET:PACKET]):
                    at += 1
                    continue
                self._synced = True
            elif data[at] != SYNC:     # bytes were lost: look for the start again
                self._synced = False
                continue
            packets.append(data[at:at + PACKET])
            at += PACKET
        self._rest = data[at:]         # half a packet waits for the next call
        return cut(b"".join(packets))


@dataclass
class TSFile:
    payloads: Slices                   # read from the file when asked for
    times: list[float]                 # when to send each, in seconds
    keyframes: list[int]               # payloads where playing can start
    duration: float
    counts: dict[int, int]             # packets with data for each PID


def _shift_time(data: bytearray, at: int, ticks: int) -> None:
    """Add to a 33 bit PTS or DTS, spread over 5 bytes with marker bits."""
    old = (((data[at] >> 1) & 7) << 30 | data[at + 1] << 22 | (data[at + 2] >> 1) << 15
           | data[at + 3] << 7 | data[at + 4] >> 1)
    new = (old + ticks) % (1 << 33)
    data[at] = (data[at] & 0xF1) | ((new >> 30) << 1)
    data[at + 1] = (new >> 22) & 0xFF
    data[at + 2] = ((new >> 15) & 0x7F) << 1 | 1
    data[at + 3] = (new >> 7) & 0xFF
    data[at + 4] = (new & 0x7F) << 1 | 1


def restamp(payload: bytes, loops: int, duration: float, counts: dict[int, int]) -> bytes:
    """Make a repeat of the file carry on where the last pass ended.

    Without this its clocks and packet counters would jump back, and players
    stall or report damage.
    """
    ticks = round(loops * duration * 90000)
    data = bytearray(payload)
    for i in range(0, len(data), PACKET):
        pid = (data[i + 1] & 0x1F) << 8 | data[i + 2]
        flags = data[i + 3]
        if flags & 0x10:               # has data, so it is counted (0 to 15)
            data[i + 3] = (flags & 0xF0) | ((flags + loops * counts.get(pid, 0)) & 0x0F)
        start = i + 4
        if flags & 0x20:               # an adaptation field, maybe with the clock
            if data[i + 4] >= 7 and data[i + 5] & 0x10:
                clock = int.from_bytes(data[i + 6:i + 12], "big")
                base = ((clock >> 15) + ticks) % (1 << 33)
                data[i + 6:i + 12] = (base << 15 | clock & 0x7FFF).to_bytes(6, "big")
            start += 1 + data[i + 4]
        # The start of a video or audio unit carries its own times
        if (data[i + 1] & 0x40 and start + 19 <= i + PACKET and data[start:start + 3] == b"\x00\x00\x01"
                and (0xC0 <= data[start + 3] <= 0xEF or data[start + 3] == 0xBD)):
            kind = data[start + 7] >> 6
            if kind & 2:
                _shift_time(data, start + 9, ticks)
            if kind == 3:
                _shift_time(data, start + 14, ticks)
    return bytes(data)


def load(file: str) -> TSFile:
    try:
        import av
    except ImportError:
        raise ImportError('MPEG-TS files need PyAV: pip install "rtsp-server[files]"') from None

    data = map_file(file)
    size = len(data) // PACKET * PACKET          # a cut-off last packet is left out
    error = ValueError(f"not an MPEG transport stream with 188-byte packets: {file}")
    if not size:
        raise error
    # One pass, a few thousand packets at a time: every packet must start with the
    # sync byte; note the program tables (PID 0) and count the packets of each PID
    tables, counts = [], Counter()
    for at in range(0, size, PACKET * 8192):
        block = data[at:min(at + PACKET * 8192, size)]
        if any(byte != SYNC for byte in block[::PACKET]):
            raise error
        for i in range(0, len(block), PACKET):
            pid = (block[i + 1] & 0x1F) << 8 | block[i + 2]
            if not pid:
                tables.append(at + i)
            if block[i + 3] & 0x10:
                counts[pid] += 1

    # Where in the file each frame begins, and when it is decoded and shown
    stamps, starts, shown = [], [], []
    others = {}                        # stream number -> display times of sound etc.
    with av.open(file, format="mpegts") as container:
        video = container.streams.video[0] if container.streams.video else None
        main = video or container.streams[0]
        sounds = [s for s in container.streams.audio if s is not main]
        for packet in container.demux([main, *sounds]):
            if packet.stream is not main and packet.size and packet.pts is not None:
                others.setdefault(packet.stream.index, []).append(float(packet.pts * packet.time_base))
            elif packet.size and packet.pos is not None and packet.dts is not None:
                stamps.append((packet.pos, float(packet.dts * packet.time_base)))
                shown.append(float((packet.pts or packet.dts) * packet.time_base))
                if video and packet.is_keyframe:
                    starts.append(packet.pos)
    if len(stamps) < 2:
        raise ValueError(f"cannot find the timing in {file}")
    stamps.sort()

    # A viewer who seeks needs the program table (PID 0) before the keyframe
    starts = [tables[found - 1] if (found := bisect_right(tables, pos)) else 0
              for pos in starts]

    # Cut into payloads, with a boundary at every place playing can start
    edges = sorted({0, size, *starts})
    payloads = Slices(data)
    for a, b in zip(edges, edges[1:]):
        payloads.cut(a, b, PAYLOAD)
    offsets = payloads.offsets

    # Time of a byte: in between the frames on either side of it
    positions = [pos for pos, _ in stamps]
    first = stamps[0][1]
    times, latest = [], 0.0
    for offset in offsets:
        i = min(max(bisect_right(positions, offset), 1), len(stamps) - 1)
        (pos_a, at_a), (pos_b, at_b) = stamps[i - 1], stamps[i]
        share = min(max((offset - pos_a) / max(pos_b - pos_a, 1), 0.0), 1.0)
        latest = max(latest, at_a + share * (at_b - at_a) - first)
        times.append(latest)

    # A pass lasts as long as its longest part, or the sound of the next pass
    # would start before this one's has ended
    lengths = [(max(t) - min(t)) * len(t) / (len(t) - 1)
               for t in (shown, *others.values()) if len(t) > 1]
    duration = max(*lengths, times[-1] + 0.001)
    keyframes = [bisect_left(offsets, start) for start in sorted(set(starts))]
    return TSFile(payloads, times, keyframes or list(range(len(payloads))), duration, counts)
