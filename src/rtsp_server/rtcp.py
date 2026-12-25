"""RTCP packets sent by the server (RFC 3550 section 6)."""
import struct

SENDER_REPORT = 200
SOURCE_DESCRIPTION = 202
CNAME = 1
NTP_EPOCH = 2_208_988_800       # seconds from 1900 (NTP) to 1970 (Unix)


def sender_report(ssrc: int, now: float, rtp_timestamp: int,
                  packets: int, octets: int) -> bytes:
    """Say which real time (now) matches which RTP timestamp, and how much was sent."""
    ntp = int((now + NTP_EPOCH) * 2**32)        # 32 bits of seconds, 32 of fraction
    report = struct.pack(
        "!BBHIQIII",
        0x80, SENDER_REPORT, 6,                 # version 2; length in words, minus one
        ssrc, ntp, rtp_timestamp & 0xFFFFFFFF,
        packets & 0xFFFFFFFF, octets & 0xFFFFFFFF,
    )
    # RTCP requires a name for the sender alongside every report
    name = b"rtsp-server"
    item = bytes([CNAME, len(name)]) + name
    item += bytes(4 - len(item) % 4)            # end marker, padded to 4 bytes
    description = struct.pack("!BBHI", 0x81, SOURCE_DESCRIPTION,
                              1 + len(item) // 4, ssrc) + item
    return report + description
