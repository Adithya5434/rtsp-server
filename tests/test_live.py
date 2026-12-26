"""Live streams: what send_frame() and send_audio() put in is what comes out."""
import threading
import time

import pytest

import depacketize
import samples
from conftest import wait_for

H264 = samples.h264_frames(30, 10)
H265 = samples.h265_frames(30, 10)


def start(server, connect, stream, tracks=1, transport="tcp"):
    client = connect(server, stream.path)
    client.open(transport, tracks)
    client.play()
    wait_for(lambda: stream.viewers >= 1, what="the viewer to start")
    return client


def live(make_server, **options):
    server = make_server()
    stream = server.add_stream("/live", **options)
    return server, stream


def ready(stream, frame):
    stream.send_frame(samples.annexb(frame))
    wait_for(lambda: stream.parameter_sets is not None)


def received(client, count, depay=depacketize.h264_nals, seconds=4):
    assert client.pump(seconds, until=lambda: sum(p.marker for p in client.of()) >= count)
    return [depay(f) for f in depacketize.frames_by_marker(client.of())]


@pytest.mark.parametrize("transport", ["tcp", "udp"])
@pytest.mark.parametrize("codec, frames, depay", [
    ("h264", H264, depacketize.h264_nals), ("h265", H265, depacketize.h265_nals)])
def test_frames_arrive_exactly(make_server, connect, codec, frames, depay, transport):
    server, stream = live(make_server, codec=codec)
    ready(stream, frames[0])
    client = start(server, connect, stream, transport=transport)
    for i, frame in enumerate(frames):
        stream.send_frame(samples.annexb(frame), timestamp=100 + i / 25)
    assert received(client, 30, depay) == frames
    stamps = [p.timestamp for p in client.of() if p.marker]
    assert [(b - a) & 0xFFFFFFFF for a, b in zip(stamps, stamps[1:])] == [3600] * 29


def test_a_new_viewer_waits_for_a_keyframe_and_gets_the_settings(make_server, connect):
    server, stream = live(make_server, codec="h264")
    ready(stream, H264[0])
    client = start(server, connect, stream)
    for frame in H264[1:10]:           # none of these can be decoded alone
        stream.send_frame(samples.annexb(frame))
    client.pump(0.3)
    assert not client.packets
    keyframe = H264[10][2:]            # an IDR sent without SPS and PPS
    stream.send_frame(samples.annexb(keyframe))
    assert received(client, 1) == [[samples.H264_SPS, samples.H264_PPS, *keyframe]]


def test_changed_settings_are_used_in_describe(make_server, connect):
    server, stream = live(make_server, codec="h264")
    ready(stream, H264[0])
    new_pps = samples.H264_PPS + b"\x01"
    stream.send_frame(samples.annexb([new_pps]))
    wait_for(lambda: stream.parameter_sets[1] == new_pps)


def test_every_viewer_gets_every_frame(make_server, connect):
    server, stream = live(make_server, codec="h264")
    ready(stream, H264[0])
    clients = [start(server, connect, stream, transport=t) for t in ("tcp", "udp", "tcp")]
    wait_for(lambda: stream.viewers == 3)
    for frame in H264:
        stream.send_frame(samples.annexb(frame))
    for client in clients:
        assert received(client, 30) == H264


def test_pause_and_resume_restarts_at_a_keyframe(make_server, connect):
    server, stream = live(make_server, codec="h264")
    ready(stream, H264[0])
    client = start(server, connect, stream)
    stream.send_frame(samples.annexb(H264[0]))
    received(client, 1)
    stream.pause()
    stream.send_frame(samples.annexb(H264[1]))
    client.pump(0.2)
    stream.resume()
    for frame in H264[2:11]:
        stream.send_frame(samples.annexb(frame))
    assert received(client, 2) == [H264[0], H264[10]]


def test_a_slow_viewer_skips_ahead_to_a_keyframe(make_server, connect):
    server, stream = live(make_server, codec="h264")
    frames = samples.h264_frames(1000, 10, size=4000)
    ready(stream, frames[0])
    client = start(server, connect, stream)
    for frame in frames:               # far faster than the client reads
        stream.send_frame(samples.annexb(frame))
    client.pump(3)
    got = [depacketize.h264_nals(f) for f in depacketize.frames_by_marker(client.of())]
    numbers = [frames.index(f) for f in got]
    assert 0 < len(numbers) < 1000, "nothing was skipped, so this test proved nothing"
    for a, b in zip(numbers, numbers[1:]):
        assert b == a + 1 or (b > a and b % 10 == 0), f"jumped from frame {a} to {b}, not a keyframe"


def test_frames_from_several_threads_stay_whole(make_server, connect):
    server, stream = live(make_server, codec="h264")
    ready(stream, H264[0])
    client = start(server, connect, stream)
    stream.send_frame(samples.annexb(H264[0]))

    def feed(part):
        for frame in part:
            stream.send_frame(samples.annexb(frame))
    parts = [samples.h264_frames(21, 100, size=2000 + n)[1:] for n in range(4)]
    threads = [threading.Thread(target=feed, args=(p,)) for p in parts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    got = received(client, 81)
    assert sorted(got[1:]) == sorted(f for p in parts for f in p)


def test_sending_junk_or_nothing_is_harmless(make_server, connect):
    server, stream = live(make_server, codec="h264")
    for data in (b"", b"junk without start codes", b"\x00\x00\x01"):
        stream.send_frame(data)
    ready(stream, H264[0])
    client = start(server, connect, stream)
    stream.send_frame(b"")
    stream.send_frame(samples.annexb(H264[0]))
    assert received(client, 1)


def test_sending_without_a_running_server(make_server):
    server = make_server(start=False)
    stream = server.add_stream("/live", codec="h264", audio_codec="pcma")
    stream.send_frame(samples.annexb(H264[0]))
    stream.send_audio(bytes(160))
    assert stream.ready and stream.viewers == 0


# ---------------------------------------------------------------- live audio
def audio_start(make_server, connect, codec, **options):
    server, stream = live(make_server, codec="h264", audio_codec=codec, **options)
    ready(stream, H264[0])
    if codec == "aac":
        stream.send_audio(samples.adts(b"settings"))
        wait_for(lambda: stream.ready)
    client = start(server, connect, stream, tracks=2)
    stream.send_frame(samples.annexb(H264[0]), timestamp=10.0)
    assert client.pump(2, until=lambda: client.of(0))
    return stream, client


@pytest.mark.parametrize("codec, data, expected, per_packet, payload_type", [
    ("pcma", samples.filler(480), [samples.filler(480)[i:i + 160] for i in (0, 160, 320)], 160, 8),
    ("pcmu", samples.filler(320), [samples.filler(320)[:160], samples.filler(320)[160:]], 160, 0),
    ("g722", samples.filler(320), [samples.filler(320)[:160], samples.filler(320)[160:]], 160, 9),
    ("g726", samples.filler(160), [samples.filler(160)[:80], samples.filler(160)[80:]], 160, 97),
    ("g726-16", samples.filler(80), [samples.filler(80)[:40], samples.filler(80)[40:]], 160, 97),
])
def test_live_audio_bytes(make_server, connect, codec, data, expected, per_packet, payload_type):
    stream, client = audio_start(make_server, connect, codec)
    stream.send_audio(data, timestamp=10.0)
    assert client.pump(2, until=lambda: len(client.of(1)) >= len(expected))
    packets = client.of(1)
    assert [p.payload for p in packets] == expected
    assert {p.payload_type for p in packets} == {payload_type}
    assert [(b.timestamp - a.timestamp) & 0xFFFFFFFF for a, b in zip(packets, packets[1:])] \
        == [per_packet] * (len(expected) - 1)


def test_live_aac(make_server, connect):
    stream, client = audio_start(make_server, connect, "aac")
    frames = [samples.filler(50, 1), samples.filler(2000, 2), samples.filler(60, 3)]
    stream.send_audio(b"".join(map(samples.adts, frames)), timestamp=10.0)
    assert client.pump(2, until=lambda: sum(p.marker for p in client.of(1)) >= 3)
    assert depacketize.aac(client.of(1)) == frames


def test_live_l16_and_opus(make_server, connect):
    stream, client = audio_start(make_server, connect, "l16", audio_rate=8000, audio_channels=1)
    stream.send_audio(bytes([1, 2] * 320), timestamp=10.0)
    assert client.pump(2, until=lambda: len(client.of(1)) >= 2)
    assert b"".join(p.payload for p in client.of(1)) == bytes([2, 1] * 320)


def test_live_opus(make_server, connect):
    stream, client = audio_start(make_server, connect, "opus")
    packets = samples.opus_packets(5)
    for i, packet in enumerate(packets):
        stream.send_audio(packet, timestamp=10.0 + i * 0.02)
    assert client.pump(2, until=lambda: len(client.of(1)) >= 5)
    assert [p.payload for p in client.of(1)] == packets


def test_audio_and_video_keep_their_distance(make_server, connect):
    stream, client = audio_start(make_server, connect, "pcma")
    stream.send_audio(bytes(160), timestamp=10.5)
    stream.send_frame(samples.annexb(H264[1]), timestamp=11.0)
    assert client.pump(2, until=lambda: client.of(1) and len({p.timestamp for p in client.of(0)}) == 2)
    reports = {r.track: r for r in client.reports}
    assert client.pump(1, until=lambda: {r.track for r in client.reports} == {0, 1})
    reports = {r.track: r for r in client.reports}

    def wall(track, clock, packet):
        return reports[track].ntp + ((packet.timestamp - reports[track].timestamp + 2**31) % 2**32 - 2**31) / clock

    assert wall(1, 8000, client.of(1)[0]) - wall(0, 90000, client.of(0)[0]) == pytest.approx(0.5, abs=0.02)


def test_audio_without_timestamps_is_continuous(make_server, connect):
    stream, client = audio_start(make_server, connect, "pcma")
    for _ in range(20):                # uneven calls, all inside the half second allowance
        stream.send_audio(bytes(160))
    assert client.pump(2, until=lambda: len(client.of(1)) >= 20)
    stamps = [p.timestamp for p in client.of(1)]
    assert [(b - a) & 0xFFFFFFFF for a, b in zip(stamps, stamps[1:])] == [160] * 19


def test_audio_timestamps_never_go_back(make_server, connect):
    stream, client = audio_start(make_server, connect, "pcma")
    stream.send_audio(bytes(160 * 50))            # one second at once
    stream.send_audio(bytes(160 * 50))
    stream.send_audio(bytes(160))
    stream.send_audio(bytes(160))
    assert client.pump(3, until=lambda: len(client.of(1)) >= 102)
    stamps = [p.timestamp for p in client.of(1)]
    assert all(((b - a) & 0xFFFFFFFF) < 2**31 for a, b in zip(stamps, stamps[1:]))


def test_audio_after_a_gap_jumps_to_the_clock(make_server, connect):
    stream, client = audio_start(make_server, connect, "pcma")
    stream.send_audio(bytes(160))
    time.sleep(0.8)                    # longer than the half second allowance
    stream.send_audio(bytes(160))
    assert client.pump(2, until=lambda: len(client.of(1)) >= 2)
    first, second = client.of(1)
    assert 0.7 * 8000 < (second.timestamp - first.timestamp) & 0xFFFFFFFF < 1.2 * 8000


# ---------------------------------------------------------------- live MJPEG and MPEG-TS
def test_live_mjpeg(make_server, connect):
    pytest.importorskip("av")
    from rtsp_server.codecs import mjpeg
    server, stream = live(make_server, codec="mjpeg")
    pictures = samples.jpeg_pictures(8)
    client = start(server, connect, stream)
    for jpeg in pictures:
        stream.send_frame(jpeg)
    assert client.pump(3, until=lambda: sum(p.marker for p in client.of()) >= 8)
    pack = mjpeg.Packetizer()
    assert [p.payload for p in client.of()] == [x for jpeg in pictures for x in pack(jpeg)]


def test_live_mjpeg_skips_a_bad_picture(make_server, connect, caplog):
    pytest.importorskip("av")
    server, stream = live(make_server, codec="mjpeg")
    client = start(server, connect, stream)
    stream.send_frame(b"not a picture")
    stream.send_frame(samples.jpeg_pictures(1)[0])
    assert client.pump(3, until=lambda: any(p.marker for p in client.of()))
    assert any("not a JPEG" in r.getMessage() for r in caplog.records)


def test_live_mpegts(make_server, connect):
    server, stream = live(make_server, codec="mpegts")
    data = b"".join(bytes([0x47, 1, 0, 0x10 | i % 16]) + samples.filler(184, i) for i in range(70))
    client = start(server, connect, stream)
    for i in range(0, len(data), 1000):
        stream.send_frame(data[i:i + 1000])
    assert client.pump(2, until=lambda: sum(len(p.payload) for p in client.of()) >= len(data))
    assert b"".join(p.payload for p in client.of()) == data
    assert all(not p.marker and p.payload_type == 33 and len(p.payload) % 188 == 0 for p in client.of())
