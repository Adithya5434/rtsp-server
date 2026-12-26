"""RTP headers and RTCP sender reports."""
import struct
import time

from rtsp_client import parse_rtcp, parse_rtp
from rtsp_server.rtp import RTPSender


def test_header_fields():
    sender = RTPSender(payload_type=97, clock=48000)
    first = sender.sequence
    packet = parse_rtp(sender.packet(b"hello", 123456, True), 0)
    assert (packet.marker, packet.payload_type, packet.sequence, packet.timestamp) == (True, 97, first, 123456)
    assert packet.ssrc == sender.ssrc and packet.payload == b"hello"
    assert parse_rtp(sender.packet(b"x", 1, False), 0).marker is False


def test_sequence_and_timestamp_wrap():
    sender = RTPSender()
    sender.sequence = 0xFFFF
    assert parse_rtp(sender.packet(b"a", 2**32 + 5, False), 0).timestamp == 5
    assert parse_rtp(sender.packet(b"b", 0, False), 0).sequence == 0


def test_report_counts_and_clock():
    sender = RTPSender(clock=8000)
    due = time.monotonic() - 1.0       # the frame was due a second ago
    for piece in (b"abc", b"defg"):
        sender.packet(piece, 1000, False, due)
    report = parse_rtcp(sender.report(), 0)
    assert (report.ssrc, report.packets, report.octets, report.cname) == (sender.ssrc, 2, 7, b"rtsp-server")
    assert 1000 + 8000 <= report.timestamp < 1000 + 8000 + 800
    assert abs(report.ntp - 2_208_988_800 - time.time()) < 1


def test_report_is_well_formed_compound_packet():
    data = RTPSender().report()
    assert len(data) % 4 == 0
    first_length = (struct.unpack_from("!H", data, 2)[0] + 1) * 4
    second_length = (struct.unpack_from("!H", data, first_length + 2)[0] + 1) * 4
    assert first_length + second_length == len(data)


def test_random_starting_points():
    senders = [RTPSender() for _ in range(50)]
    assert len({s.ssrc for s in senders}) == 50
    assert len({s.sequence for s in senders}) > 40
