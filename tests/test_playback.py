"""Playing files: every byte, timestamp and marker, over TCP and UDP."""
import time
from itertools import accumulate

import pytest

import depacketize
import samples
from conftest import wait_for

FPS, GOP = 50, 10
FRAMES = {"h264": samples.h264_frames(100, GOP), "h265": samples.h265_frames(100, GOP)}
NALS = {"h264": depacketize.h264_nals, "h265": depacketize.h265_nals}
TICKS = 90000 // FPS


def video_file(write, codec="h264", frames=None):
    frames = frames or FRAMES[codec]
    return write(f"v.{codec}", samples.annexb([n for f in frames for n in f]))


def play(server, connect, path="/v", transport="tcp", tracks=1, start=None):
    client = connect(server, path)
    client.open(transport, tracks)
    client.play(start)
    return client


def collect(client, frames, track=0, seconds=6):
    """Wait until this many whole video frames have arrived, and return them."""
    done = lambda: sum(p.marker for p in client.of(track)) >= frames
    assert client.pump(seconds, until=done), "not enough frames arrived"
    return list(depacketize.frames_by_marker(client.of(track)))[:frames]


def check_numbering(packets):
    assert len({p.ssrc for p in packets}) == 1
    for a, b in zip(packets, packets[1:]):
        assert b.sequence == (a.sequence + 1) & 0xFFFF, "a packet is missing or out of order"


def steps(values):
    return [(b - a) & 0xFFFFFFFF for a, b in zip(values, values[1:])]


@pytest.mark.parametrize("transport", ["tcp", "udp"])
@pytest.mark.parametrize("codec", ["h264", "h265"])
def test_video_arrives_exactly(make_server, write, connect, codec, transport):
    server = make_server()
    server.add_stream("/v", file=video_file(write, codec), fps=FPS)
    client = play(server, connect, transport=transport)
    frames = collect(client, 60)
    assert [NALS[codec](f) for f in frames] == FRAMES[codec][:60]
    assert steps([f[0].timestamp for f in frames]) == [TICKS] * 59
    packets = client.of()
    check_numbering(packets)
    assert {p.payload_type for p in packets} == {96}
    assert max(len(p.payload) for p in packets) <= 1400


def test_frames_are_paced_in_real_time(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS)
    client = play(server, connect, transport="udp")
    frames = collect(client, 76)
    taken = frames[-1][0].arrived - frames[0][0].arrived
    assert 1.5 - 0.1 < taken < 1.5 + 0.3
    # Windows timers tick every 15.6 ms (with Python before 3.13, asyncio also
    # rounds to them), so single frames go early or late. Judge five at a time.
    spans = sorted(b[0].arrived - a[0].arrived for a, b in zip(frames, frames[5:]))
    assert 0.07 < spans[len(spans) // 2] < 0.13, "frames are not paced"
    gaps = [b[0].arrived - a[0].arrived for a, b in zip(frames, frames[1:])]
    assert max(gaps) < 0.5, "the stream stalled"


@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_sender_reports_tie_both_tracks_to_one_clock(make_server, write, connect, transport):
    server = make_server()
    sound = write("a.aac", b"".join(map(samples.adts, samples.aac_frames(94))))
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=sound)
    client = play(server, connect, transport=transport, tracks=2)
    client.pump(3, until=lambda: {r.track for r in client.reports} == {0, 1})
    reports = {r.track: r for r in client.reports}
    assert set(reports) == {0, 1}
    assert reports[0].ssrc == client.of(0)[0].ssrc and reports[1].ssrc == client.of(1)[0].ssrc

    def wall_time(track, clock):       # when the first packet of a track is due
        report, first = reports[track], client.of(track)[0]
        behind = (report.timestamp - first.timestamp) & 0xFFFFFFFF
        return report.ntp - behind / clock

    # Each report reads two clocks, which before Python 3.13 step 16 ms on Windows
    slack = 0.01 + 2 * time.get_clock_info("monotonic").resolution
    assert wall_time(0, 90000) == pytest.approx(wall_time(1, 48000), abs=slack)


AUDIO_FILES = {
    # name: (file name, file bytes, what each RTP packet must hold, clock, payload type, samples per packet)
    "pcma": ("a.al", samples.filler(160 * 50), 160, 8000, 8, 160),
    "pcmu": ("a.ul", samples.filler(160 * 50), 160, 8000, 0, 160),
    "g722": ("a.g722", samples.filler(160 * 50), 160, 8000, 9, 160),
    "g726": ("a.g726", samples.filler(80 * 50), 80, 8000, 97, 160),
}


@pytest.mark.parametrize("transport", ["tcp", "udp"])
@pytest.mark.parametrize("name", AUDIO_FILES)
def test_raw_audio_files(make_server, write, connect, name, transport):
    file, data, size, clock, payload_type, per_packet = AUDIO_FILES[name]
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write(file, data))
    client = play(server, connect, transport=transport, tracks=2)
    assert client.pump(3, until=lambda: len(client.of(1)) >= 40)
    packets = client.of(1)[:40]
    assert b"".join(p.payload for p in packets) == data[:40 * size]
    assert steps([p.timestamp for p in packets]) == [per_packet] * 39
    assert {(p.payload_type, p.marker) for p in packets} == {(payload_type, False)}
    check_numbering(packets)


def test_aac_file(make_server, write, connect):
    frames = samples.aac_frames(94)
    frames[5] = samples.filler(3000)   # needs three packets
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.aac", b"".join(map(samples.adts, frames))))
    client = play(server, connect, tracks=2)
    assert client.pump(3, until=lambda: sum(p.marker for p in client.of(1)) >= 60)
    packets = client.of(1)
    packets = packets[:[i for i, p in enumerate(packets) if p.marker][59] + 1]
    assert depacketize.aac(packets) == frames[:60]
    stamps = [p.timestamp for p in packets if p.marker]
    assert steps(stamps) == [1024] * 59


def test_opus_file(make_server, write, connect):
    packets_in = samples.opus_packets(100)
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.opus", samples.ogg_opus(packets_in)))
    client = play(server, connect, tracks=2)
    assert client.pump(3, until=lambda: len(client.of(1)) >= 50)
    packets = client.of(1)[:50]
    assert [p.payload for p in packets] == packets_in[:50]
    assert steps([p.timestamp for p in packets]) == [960] * 49


def test_wav_file(make_server, write, connect):
    data = samples.filler(2 * 2 * 48000)
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.wav", samples.wav(data, 48000, 2)))
    client = play(server, connect, tracks=2)
    assert client.pump(3, until=lambda: len(client.of(1)) >= 100)
    received = b"".join(p.payload for p in client.of(1)[:100])
    swapped = b"".join(data[i:i + 2][::-1] for i in range(0, len(received), 2))
    assert received == swapped
    assert steps([p.timestamp for p in client.of(1)[:100]]) == [350] * 99


def test_either_track_can_be_played_alone(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.al", samples.filler(16000)))
    for track in (0, 1):
        client = connect(server, "/v")
        client.describe()
        assert client.setup(track).status == 200
        client.play()
        client.pump(0.4)
        assert client.packets and {p.track for p in client.packets} == {track}


def test_audio_longer_than_the_video_is_cut(make_server, write, connect):
    server = make_server()             # 0.4 s of picture, 2 s of sound
    server.add_stream("/v", file=video_file(write, frames=FRAMES["h264"][:20]), fps=FPS,
                      audio=write("a.al", samples.filler(16000)), loop=False)
    client = play(server, connect, tracks=2)
    client.pump(1.0)
    assert len(client.of(1)) == 20
    assert sum(p.marker for p in client.of(0)) == 20


def test_audio_shorter_than_the_video_leaves_silence(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.al", samples.filler(160 * 10)))
    client = play(server, connect, tracks=2)
    collect(client, 150)               # one and a half passes
    assert len(client.of(1)) == 20     # ten packets in each
    stamps = [p.timestamp for p in client.of(1)]
    assert (stamps[10] - stamps[0]) & 0xFFFFFFFF == 16000     # the next pass, 2 s later


# ---------------------------------------------------------------- loop, end, seek, pause
def test_loop_carries_on(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write, frames=FRAMES["h264"][:20]), fps=FPS)
    client = play(server, connect)
    frames = collect(client, 70)
    assert [NALS["h264"](f) for f in frames] == [FRAMES["h264"][i % 20] for i in range(70)]
    assert steps([f[0].timestamp for f in frames]) == [TICKS] * 69
    check_numbering(client.of())


def test_no_loop_stops_and_can_start_again(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write, frames=FRAMES["h264"][:20]), fps=FPS, loop=False)
    client = play(server, connect)
    collect(client, 20)
    client.pump(0.3)
    assert sum(p.marker for p in client.of()) == 20
    wait_for(lambda: server.streams["/v"].viewers == 0)
    assert client.request("PAUSE").status == 455
    client.packets.clear()
    client.play()
    assert [NALS["h264"](f) for f in collect(client, 20)] == FRAMES["h264"][:20]


@pytest.mark.parametrize("asked, first", [(0.0, 0), (0.19, 0), (0.2, 10), (1.0, 50), (1.19, 50), (1.999, 90)])
def test_seek_starts_at_the_keyframe_before(make_server, write, connect, asked, first):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS)
    client = connect(server, "/v")
    client.open()
    reply = client.play(f"npt={asked}-")
    assert reply.headers["Range"] == f"npt={first / FPS:.3f}-"
    frames = collect(client, 8)
    assert [NALS["h264"](f) for f in frames] == FRAMES["h264"][first:first + 8]


def test_seek_moves_the_sound_too(make_server, write, connect):
    data = samples.filler(160 * 100)
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS, audio=write("a.al", data))
    client = connect(server, "/v")
    client.open(tracks=2)
    client.play("npt=1.0-")
    assert client.pump(2, until=lambda: len(client.of(1)) >= 5)
    assert b"".join(p.payload for p in client.of(1)[:5]) == data[8000:8800]


def test_seek_while_playing(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS)
    client = play(server, connect)
    collect(client, 5)
    client.send_raw(f"PLAY {client.url} RTSP/1.0\r\nCSeq: 99\r\nSession: {client.session}\r\n"
                    f"Range: npt=1.4-\r\n\r\n".encode())
    deadline = time.monotonic() + 3
    reply = None
    while reply is None:               # packets may still be on their way
        item = client._take()
        if item is None:
            client._fill(deadline - time.monotonic())
        elif item is not True:
            reply = item
    assert reply.status == 200 and reply.headers["Range"] == "npt=1.400-"
    client.packets.clear()
    assert [NALS["h264"](f) for f in collect(client, 5)] == FRAMES["h264"][70:75]


def pause(client):
    """PAUSE, keeping packets that were already on their way."""
    client.cseq += 1
    client.send_raw(f"PAUSE {client.url} RTSP/1.0\r\nCSeq: {client.cseq}\r\nSession: {client.session}\r\n\r\n".encode())
    deadline = time.monotonic() + 3
    while True:
        item = client._take()
        if item is None:
            client._fill(deadline - time.monotonic())
        elif item is not True:
            assert item.status == 200
            return


def test_pause_stops_and_play_resumes(make_server, write, connect):
    server = make_server()
    server.add_stream("/v", file=video_file(write), fps=FPS)
    client = play(server, connect)
    collect(client, 10)
    pause(client)
    count = len(client.packets)
    client.pump(0.5)
    assert len(client.packets) == count, "packets arrived while paused"
    reply = client.play()
    assert float(reply.headers["Range"][4:-1]) == pytest.approx(count and 0.2, abs=0.15)
    frames = collect(client, 40)
    assert [NALS["h264"](f) for f in frames] == FRAMES["h264"][:40], "resume lost or repeated a frame"
    check_numbering(client.of())


def test_stream_pause_and_resume(make_server, write, connect):
    server = make_server(session_timeout=1)
    stream = server.add_stream("/v", file=video_file(write), fps=FPS)
    client = play(server, connect, transport="udp")
    collect(client, 5)
    stream.pause()
    client.pump(0.2)
    count = len(client.packets)
    client.pump(1.5)                   # longer than the session timeout
    assert len(client.packets) == count
    assert client.session in server.sessions, "a paused stream timed its viewer out"
    stream.resume()
    assert client.pump(1, until=lambda: len(client.packets) > count)


def test_viewers_are_independent(make_server, write, connect):
    server = make_server()
    stream = server.add_stream("/v", file=video_file(write), fps=FPS)
    first = play(server, connect)
    collect(first, 30)
    second = play(server, connect, start="npt=1.6-")
    assert [NALS["h264"](f) for f in collect(second, 10)] == FRAMES["h264"][80:90]
    assert [NALS["h264"](f) for f in collect(first, 40)] == FRAMES["h264"][:40]
    assert first.of()[0].ssrc != second.of()[0].ssrc
    assert stream.viewers == 2


def test_many_viewers_at_once(make_server, write, connect):
    server = make_server()
    stream = server.add_stream("/v", file=video_file(write), fps=FPS)
    clients = [play(server, connect, transport="udp") for _ in range(20)]
    wait_for(lambda: stream.viewers == 20)
    for client in clients:
        assert [NALS["h264"](f) for f in collect(client, 20)] == FRAMES["h264"][:20]
    for client in clients:
        client.close()
    wait_for(lambda: stream.viewers == 0 and not server.sessions)
