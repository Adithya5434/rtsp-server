import secrets
import struct
import time

from .rtcp import sender_report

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
        self.packets = 0               # totals for sender reports
        self.octets = 0                # payload bytes, without headers
        self.timestamp = 0             # of the latest frame,
        self.sent_at = 0.0             # and when it was first sent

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
        if not self.packets or timestamp != self.timestamp:
            self.timestamp, self.sent_at = timestamp, time.monotonic()
        self.packets += 1
        self.octets += len(payload)
        return header + payload

    def report(self) -> bytes:
        """A sender report for this moment."""
        # The timestamp the video clock shows now: latest frame plus time since
        elapsed = time.monotonic() - self.sent_at
        return sender_report(self.ssrc, time.time(), self.timestamp + int(elapsed * 90000),
                             self.packets, self.octets)