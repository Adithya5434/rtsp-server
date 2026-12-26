"""MJPEG video: every frame is a whole JPEG picture (RFC 2435).

PyAV (FFmpeg) does the RTP packing, which takes a JPEG apart. It offers the
names h264.py does; here a "NAL unit" is one ready-made RTP payload.
"""
from fractions import Fraction

from ..rtp import MAX_PAYLOAD

NAME = "MJPEG"
PAYLOAD_TYPE = 26                      # fixed number for JPEG
MARKS_FRAMES = True
PARAMETER_SETS = ()                    # every picture carries its own settings
RTP_HEADER = 12
RESTART_HEADER = 4


def nal_type(payload: bytes) -> int:
    return 0


def is_keyframe(payload: bytes) -> bool:
    return True                        # any picture can be decoded on its own


def fragment(payload: bytes, size: int) -> list[bytes]:
    return [payload]                   # already cut to size


def sdp_lines(sets: list[bytes]) -> list[str]:
    return [f"a=rtpmap:{PAYLOAD_TYPE} JPEG/90000"]


def picture_size(jpeg: bytes) -> tuple[int, int] | None:
    """Width and height from a baseline JPEG's frame header."""
    start = 2
    while start + 9 <= len(jpeg) and jpeg[start] == 0xFF:
        marker = jpeg[start + 1]
        if marker == 0xFF:             # padding before a marker
            start += 1
            continue
        if marker in (0xC0, 0xC1):
            height = int.from_bytes(jpeg[start + 5:start + 7], "big")
            return int.from_bytes(jpeg[start + 7:start + 9], "big"), height
        start += 2 + int.from_bytes(jpeg[start + 2:start + 4], "big")
    return None


def restart_interval(jpeg: bytes) -> int:
    """How often the picture has restart markers (its DRI segment); 0 for never."""
    start = 2
    while start + 6 <= len(jpeg) and jpeg[start] == 0xFF and jpeg[start + 1] != 0xDA:
        if jpeg[start + 1] == 0xFF:    # padding before a marker
            start += 1
            continue
        if jpeg[start + 1] == 0xDD:
            return int.from_bytes(jpeg[start + 4:start + 6], "big")
        start += 2 + int.from_bytes(jpeg[start + 2:start + 4], "big")
    return 0


def add_restart_header(payload: bytes, interval: int) -> bytes:
    """Tell the player about restart markers (RFC 2435 section 3.1.7).

    FFmpeg sends the markers but never says so, which breaks the picture. The
    type goes up by 64, and 4 bytes follow the main header. 0xFFFF means the
    packets were not cut at the markers, so the frame is to be joined whole.
    """
    header = interval.to_bytes(2, "big") + b"\xff\xff"
    return payload[:4] + bytes([payload[4] | 64]) + payload[5:8] + header + payload[8:]


def both_tables(payload: bytes) -> bytes:
    """RFC 2435 types 0 and 1 use a table for brightness and one for colour.

    A picture with one table for both is sent with it twice (FFmpeg 9 wants two).
    """
    if payload[1:4] == bytes(3) and payload[5] >= 128 and payload[10:12] == (64).to_bytes(2, "big"):
        return payload[:10] + (128).to_bytes(2, "big") + payload[12:76] * 2 + payload[76:]
    return payload


class _Sink:
    """Collects the RTP packets FFmpeg writes: one write is one packet."""

    def __init__(self):
        self.packets = []

    def write(self, data) -> int:
        self.packets.append(bytes(data))
        return len(data)


class Packetizer:
    """Turns JPEG pictures into RTP payloads."""

    def __init__(self):
        try:
            import av
        except ImportError:
            raise ImportError('MJPEG needs PyAV: pip install "rtsp-server[files]"') from None
        self._av = av
        self._sink = _Sink()
        self._output = self._video = self._size = None
        self._count = 0

    def __call__(self, jpeg: bytes) -> list[bytes]:
        error = ValueError("not a JPEG this server can send: it must be baseline, 4:2:0 or "
                           "4:2:2, with the standard Huffman tables and at most 2040 pixels a side")
        size = picture_size(jpeg) if jpeg.startswith(b"\xff\xd8") else None
        if size is None or not all(0 < side <= 2040 for side in size):
            raise error
        # FFmpeg puts the size it was opened with into every packet, so open
        # again whenever the pictures change size
        if size != self._size:
            self._output = self._av.open(self._sink, "w", format="rtp",
                                         buffer_size=MAX_PAYLOAD + RTP_HEADER - RESTART_HEADER - 64)
            self._video = self._output.add_mux_stream("mjpeg", width=size[0], height=size[1])
            self._size = size
        packet = self._av.Packet(jpeg)
        packet.stream = self._video
        packet.pts = packet.dts = self._count
        packet.time_base = Fraction(1, 90000)
        self._count += 1
        self._sink.packets.clear()
        try:
            self._output.mux(packet)
        except self._av.FFmpegError:
            raise error from None
        # Skip RTCP (types 200-204) and drop FFmpeg's RTP header: we add our own
        payloads = [both_tables(data[RTP_HEADER:]) for data in self._sink.packets
                    if not 200 <= data[1] <= 204]
        if not payloads:
            raise error
        interval = restart_interval(jpeg)
        if interval:
            payloads = [add_restart_header(payload, interval) for payload in payloads]
        return payloads


def read_file(file: str):
    """Yields the pictures in a raw .mjpeg file: JPEGs one after another."""
    try:
        import av
    except ImportError:
        raise ImportError('MJPEG needs PyAV: pip install "rtsp-server[files]"') from None
    with av.open(file, format="mjpeg") as container:
        for packet in container.demux(container.streams.video[0]):
            if packet.size:
                yield bytes(packet)
