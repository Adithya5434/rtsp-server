"""Real files read with PyAV: MP4 and MKV, MPEG-TS, MJPEG and odd audio."""
from fractions import Fraction

import pytest

import depacketize
import samples
from conftest import add_file
from rtsp_server import media
from rtsp_server.codecs import mjpeg
from rtsp_server.codecs.h264 import split_nals
from test_playback import collect, play, video_file

av = pytest.importorskip("av")


def demuxed(path, kind):
    """(bytes, seconds shown) of each packet, straight from PyAV."""
    with av.open(path) as container:
        stream = getattr(container.streams, kind)[0]
        return [(bytes(p), float(p.pts * p.time_base)) for p in container.demux(stream) if p.size]


def decoded_count(codec, frames):
    context = av.CodecContext.create(codec, "r")
    count = 0
    for frame in frames:
        count += len(context.decode(av.Packet(samples.annexb(frame))))
    return count + len(context.decode(None))


@pytest.fixture(scope="module")
def movies(tmp_path_factory):
    folder = tmp_path_factory.mktemp("movies")
    make = lambda name, **options: str(samples.write_container(folder / name, **options))
    return {
        "h264.mp4": make("h264.mp4"),
        "h264.mkv": make("h264.mkv"),
        "bframes.mp4": make("b.mp4", bframes=2),
        "h265.mp4": make("h265.mp4", video="libx265"),
        "opus.mkv": make("o.mkv", audio="libopus"),
        "mp3.mp4": make("m.mp4", audio="libmp3lame"),
        "mjpeg.avi": make("j.avi", video="mjpeg", audio=None),
        "silent.mp4": make("s.mp4", audio=None),
        "mpeg4.mp4": make("bad.mp4", video="mpeg4", audio=None),
        "ac3.mp4": make("ac3.mp4", audio="ac3"),
    }


@pytest.mark.parametrize("name, codec, audio", [
    ("h264.mp4", "h264", "aac"), ("h264.mkv", "h264", "aac"), ("h265.mp4", "h265", "aac"),
    ("opus.mkv", "h264", "opus"), ("mp3.mp4", "h264", "mp3"), ("mjpeg.avi", "mjpeg", None),
    ("silent.mp4", "h264", None),
])
def test_stream_from_a_container(make_server, movies, name, codec, audio):
    server = make_server(start=False)
    stream = add_file(server, "/v", movies[name])
    assert (stream.codec, stream.has_audio) == (codec, audio is not None)
    assert audio is None or stream.audio_codec == audio
    assert len(stream.frames) == 50
    assert stream.duration == pytest.approx(2.0, abs=0.05)
    assert stream.keyframes[0] == 0
    assert codec == "mjpeg" or stream.keyframes == [0, 10, 20, 30, 40]


@pytest.mark.parametrize("transport", ["tcp", "udp"])
@pytest.mark.parametrize("name, codec, depay", [
    ("h264.mp4", "h264", depacketize.h264_nals), ("h264.mkv", "h264", depacketize.h264_nals),
    ("h265.mp4", "hevc", depacketize.h265_nals)])
def test_container_video_is_delivered_decodable(make_server, movies, connect, name, codec, depay, transport):
    server = make_server()
    add_file(server, "/v", movies[name])
    client = play(server, connect, transport=transport)
    frames = [depay(f) for f in collect(client, 50)]
    assert decoded_count(codec, frames) == 50
    source = [split_nals(data) for data, _ in demuxed(movies[name], "video")]
    assert len(source) == 50


def test_container_audio_is_delivered_exactly(make_server, movies, connect):
    server = make_server()
    add_file(server, "/v", movies["h264.mp4"])
    client = play(server, connect, tracks=2)
    assert client.pump(3, until=lambda: sum(p.marker for p in client.of(1)) >= 60)
    got = depacketize.aac(client.of(1))[:60]
    source = [data for data, _ in demuxed(movies["h264.mp4"], "audio")]
    start = source.index(got[0])       # the encoder's warm-up frames are skipped
    assert start <= 2 and got == source[start:start + 60]


def test_b_frames_carry_presentation_times(make_server, movies, connect):
    server = make_server()
    add_file(server, "/v", movies["bframes.mp4"])
    client = play(server, connect)
    frames = collect(client, 50)
    stamps = [f[0].timestamp for f in frames]
    relative = [((s - stamps[0] + 2**31) % 2**32 - 2**31) for s in stamps]
    shown = [t for _, t in demuxed(movies["bframes.mp4"], "video")]
    assert relative == [round((t - shown[0]) * 90000) for t in shown]
    assert relative != sorted(relative), "the file has no B-frames, so nothing was tested"


@pytest.mark.parametrize("name, message", [("mpeg4.mp4", "unsupported video codec"), ("ac3.mp4", "unsupported audio codec")])
def test_unsupported_codecs_are_named(make_server, movies, name, message):
    with pytest.raises(ValueError, match=message):
        add_file(make_server(start=False), "/v", movies[name])


def test_an_audio_file_replaces_the_container_sound(make_server, movies, write):
    stream = add_file(make_server(start=False), "/v", movies["h264.mp4"], audio=write("a.al", bytes(1600)))
    assert stream.audio_codec == "pcma"


def test_a_broken_container_is_refused(make_server, write):
    with pytest.raises(Exception) as error:
        add_file(make_server(start=False), "/v", write("x.mp4", b"not a movie" * 100))
    assert isinstance(error.value, (ValueError, OSError))


@pytest.mark.parametrize("name, options, codec", [
    ("a.wav", dict(encoder="pcm_alaw", rate=8000), "pcma"),
    ("a.wav", dict(encoder="pcm_mulaw", rate=8000), "pcmu"),
    ("a.wav", dict(encoder="g722", rate=16000), "g722"),
    ("a.wav", dict(encoder="g726", rate=8000, bit_rate=32000), "g726-32"),
    ("a.wav", dict(encoder="g726", rate=8000, bit_rate=24000), "g726-24"),
    ("a.mp3", dict(encoder="libmp3lame", rate=44100), "mp3"),
])
def test_audio_files_that_need_pyav(make_server, write, tmp_path, name, options, codec):
    path = tmp_path / name
    rate = options["rate"]
    with av.open(str(path), "w") as out:
        stream = out.add_stream(options["encoder"], rate=rate, layout="mono")
        if "bit_rate" in options:
            stream.codec_context.bit_rate = options["bit_rate"]
        context = stream.codec_context
        context.open(strict=False)
        size = context.frame_size or 960
        for start in range(0, rate, size):
            frame = av.AudioFrame(format=context.format.name, layout="mono", samples=size)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.sample_rate, frame.pts, frame.time_base = rate, start, Fraction(1, rate)
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
    video = video_file(write)
    stream = add_file(make_server(start=False), "/v", video, audio=str(path))
    assert stream.audio_codec == codec
    assert stream.audio.duration == pytest.approx(1.0, abs=0.15)
    assert stream.audio.frames


def test_load_audio_without_sound(movies):
    with pytest.raises(ValueError, match="no audio"):
        media.load_audio(movies["silent.mp4"])


def test_mjpeg_file(make_server, write, connect):
    pictures = samples.jpeg_pictures(25)
    server = make_server()
    add_file(server, "/v", write("v.mjpeg", b"".join(pictures)), fps=50)
    client = play(server, connect)
    frames = collect(client, 25)
    pack = mjpeg.Packetizer()
    assert [[p.payload for p in f] for f in frames] == [pack(j) for j in pictures]


def test_mpegts_file(make_server, tmp_path, connect):
    path = samples.write_container(tmp_path / "v.ts", gop=10)
    server = make_server()
    add_file(server, "/v", str(path))
    client = play(server, connect)
    data = path.read_bytes()
    assert client.pump(5, until=lambda: sum(len(p.payload) for p in client.of()) >= len(data))
    assert b"".join(p.payload for p in client.of())[:len(data)] == data
    assert all(not p.marker and p.payload_type == 33 for p in client.of())


def test_a_codec_that_contradicts_the_file_is_refused(make_server, movies):
    stream = make_server(start=False).add_stream("/x", codec="h265")
    with pytest.raises(ValueError, match="holds h264"):
        stream.set_file(movies["h264.mp4"])
    assert stream.file is None and stream.codec == "h265"


def test_a_transport_stream_takes_no_audio_file(make_server, write):
    with pytest.raises(ValueError, match="carries its own sound"):
        make_server(start=False).add_stream("/x").set_file(write("v.ts", bytes(188)), audio=write("a.al", bytes(800)))
