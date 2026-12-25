import secrets
import struct
import time

from .rtcp import sender_report

PAYLOAD_TYPE = 96
MAX_PAYLOAD = 1400                    # bytes of video in one packet


class RTPSender:
    def __init__(self, payload_type: int = PAYLOAD_TYPE, clock: int = 90000):
        self.payload_type = payload_type
        self.clock = clock             # timestamp steps per second
        self.sequence = secrets.randbits(16)
        self.ssrc = secrets.randbits(32)
        self.packets = 0               # totals for sender reports
        self.octets = 0                # payload bytes, without headers
        self.timestamp = 0             # of the latest frame,
        self.sent_at = 0.0             # and when it was first sent

    def packet(self, payload: bytes, timestamp: int, marker: bool,
               due: float | None = None) -> bytes:
        """due is when this frame should be sent; reports use it to keep tracks in step."""
        header = struct.pack(
            "!BBHII",
            0x80,
            (marker << 7) | self.payload_type,
            self.sequence,
            timestamp & 0xFFFFFFFF,
            self.ssrc,
        )
        self.sequence = (self.sequence + 1) & 0xFFFF
        if not self.packets or timestamp != self.timestamp:
            self.timestamp = timestamp
            self.sent_at = time.monotonic() if due is None else due
        self.packets += 1
        self.octets += len(payload)
        return header + payload

    def report(self) -> bytes:
        """A sender report for this moment."""
        # The timestamp the video clock shows now: latest frame plus time since
        elapsed = time.monotonic() - self.sent_at
        return sender_report(self.ssrc, time.time(), self.timestamp + int(elapsed * self.clock),
                             self.packets, self.octets)