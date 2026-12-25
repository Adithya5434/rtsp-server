import secrets
import struct

PAYLOAD_TYPE = 96
MAX_PAYLOAD = 1400


def fragment(nal: bytes, size: int = MAX_PAYLOAD) -> list[bytes]:
    if len(nal) <= size:
        return [nal]
    indicator = (nal[0] & 0xE0) | 28
    kind = nal[0] & 0x1F
    data = nal[1:]
    step = size - 2
    chunks = [data[i:i + step] for i in range(0, len(data), step)]
    pieces = []
    for i, chunk in enumerate(chunks):
        header = kind
        if i == 0:
            header |= 0x80
        if i == len(chunks) - 1:
            header |= 0x40
        pieces.append(bytes([indicator, header]) + chunk)
    return pieces


class RTPSender:
    def __init__(self):
        self.sequence = secrets.randbits(16)
        self.ssrc = secrets.randbits(32)

    def packet(self, payload: bytes, timestamp: int, marker: bool) -> bytes:
        header = struct.pack(
            "!BBHII",
            0x80,
            (marker << 7) | PAYLOAD_TYPE,
            self.sequence,
            timestamp & 0xFFFFFFFF,
            self.ssrc,
        )
        self.sequence = (self.sequence + 1) & 0xFFFF
        return header + payload