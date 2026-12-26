"""A real player: ffmpeg decodes the stream and every picture is compared.

Skipped when ffmpeg is not installed.
"""
import shutil
import subprocess

import pytest

import samples

pytest.importorskip("av")
pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")


def hashes(arguments, count, stream="v"):
    result = subprocess.run(
        ["ffmpeg", "-v", "error", *arguments, "-map", f"0:{stream}", f"-frames:{stream}", str(count), "-f", "framemd5", "-"],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    # Over UDP, ffmpeg reports a port that was taken and then tries another
    errors = [line for line in result.stderr.splitlines() if "bind failed" not in line]
    assert not "".join(errors).strip(), f"ffmpeg complained: {result.stderr}"
    return [line.split(",")[5].strip() for line in result.stdout.splitlines() if line and line[0] != "#"]


@pytest.fixture(scope="module")
def movies(tmp_path_factory):
    folder = tmp_path_factory.mktemp("players")
    make = lambda name, **options: str(samples.write_container(folder / name, frames=75, gop=25, **options))
    return {"h264": make("h264.mp4"), "h265": make("h265.mp4", video="libx265"),
            "bframes": make("b.mp4", bframes=2), "mjpeg": make("j.avi", video="mjpeg", audio=None)}


@pytest.mark.parametrize("transport", ["tcp", "udp", "udp_multicast"])
@pytest.mark.parametrize("name", ["h264", "h265", "bframes", "mjpeg"])
def test_pictures_match_the_file(make_server, movies, name, transport):
    server = make_server()
    server.add_stream("/v", file=movies[name], multicast=True)
    url = f"rtsp://127.0.0.1:{server.port}/v"
    source = hashes(["-i", movies[name]], 75)
    got = hashes(["-rtsp_transport", transport, "-i", url], 50)
    assert len(got) == 50
    assert all(frame in source for frame in got), "a picture arrived damaged"
    positions = [source.index(frame) for frame in got]
    assert positions == sorted(positions), "pictures out of order"


@pytest.mark.parametrize("transport", ["tcp", "udp"])
def test_pictures_with_restart_markers(make_server, write, transport):
    pictures = samples.jpeg_pictures(40, 320, 240, threads=4)
    assert all(b"\xff\xdd" in jpeg for jpeg in pictures), "no restart markers, nothing tested"
    path = write("r.mjpeg", b"".join(pictures))
    server = make_server()
    server.add_stream("/v", file=path)
    source = hashes(["-i", path], 40)
    got = hashes(["-rtsp_transport", transport, "-i", f"rtsp://127.0.0.1:{server.port}/v"], 25)
    assert len(got) == 25 and all(frame in source for frame in got), "a picture arrived damaged"


def test_seek(make_server, movies):
    server = make_server()
    server.add_stream("/v", file=movies["h264"])
    url = f"rtsp://127.0.0.1:{server.port}/v"
    source = hashes(["-i", movies["h264"]], 75)
    got = hashes(["-rtsp_transport", "tcp", "-ss", "2", "-i", url], 10)
    # FFmpeg sometimes hands over one picture it received before seeking
    assert source[50:59] in (got[:9], got[1:10])


def test_password(make_server, movies):
    server = make_server(username="viewer", password="test-only")
    server.add_stream("/v", file=movies["h264"])
    url = f"rtsp://viewer:test-only@127.0.0.1:{server.port}/v"
    assert len(hashes(["-rtsp_transport", "tcp", "-i", url], 20)) == 20


@pytest.mark.parametrize("name", ["a.al", "a.ul", "a.g722", "a.opus"])
def test_audio_decodes(make_server, write, name):
    video = write("v.h264", samples.annexb([n for f in samples.h264_frames(50) for n in f]))
    data = samples.ogg_opus([b"\xf8\xff\xfe"] * 100) if name == "a.opus" else samples.filler(16000)
    server = make_server()
    server.add_stream("/v", file=video, audio=write(name, data))
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-allowed_media_types", "audio",
         "-i", f"rtsp://127.0.0.1:{server.port}/v", "-t", "1", "-f", "null", "-"],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and not result.stderr.strip(), result.stderr
