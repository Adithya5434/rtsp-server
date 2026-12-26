"""Files stay on disk: adding a stream must not load them into memory."""
import gc
import subprocess
import sys
import tracemalloc

import pytest

import depacketize
import samples
from conftest import wait_for
from rtsp_server.store import BLOCK, Chunks, Frames, Slices, Spool, map_file
from test_playback import collect, play

MEGABYTE = 1024 * 1024
SIZE = 24 * MEGABYTE                   # big enough that keeping it would show


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    """Large files of every kind that needs nothing but the standard library."""
    folder = tmp_path_factory.mktemp("big")
    def write(name, data):
        path = folder / name
        path.write_bytes(data)
        return str(path)
    frames = samples.h264_frames(600, 25, size=30000)
    h265 = samples.h265_frames(600, 25, size=30000)
    sound = bytes(range(1, 251)) * (SIZE // 250)
    return {
        "frames": frames,
        "v.h264": write("v.h264", samples.annexb([n for f in frames for n in f])),
        "v.h265": write("v.h265", samples.annexb([n for f in h265 for n in f])),
        "small.h264": write("small.h264", samples.annexb([n for f in samples.h264_frames(20) for n in f])),
        "a.al": write("a.al", sound),
        "a.g722": write("a.g722", sound),
        "a.g726": write("a.g726", sound),
        "a.wav": write("a.wav", samples.wav(sound[:SIZE // 4 * 4], 48000, 2)),
        "a.aac": write("a.aac", samples.adts(samples.filler(4000)) * (SIZE // 4007)),
        "a.opus": write("a.opus", samples.ogg_opus([b"\xf8" + samples.filler(4000)] * (SIZE // 4001))),
    }


def memory_of(build):
    """(bytes still held, most held at once) while build() runs and after."""
    gc.collect()
    tracemalloc.start()
    try:
        result = build()
        gc.collect()
        kept, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, kept, peak


@pytest.mark.parametrize("video, audio", [
    ("v.h264", None), ("v.h265", None), ("small.h264", "a.al"), ("small.h264", "a.g722"),
    ("small.h264", "a.g726"), ("small.h264", "a.wav"), ("small.h264", "a.aac"), ("small.h264", "a.opus"),
])
def test_adding_a_large_file_takes_little_memory(make_server, big, video, audio):
    server = make_server(start=False)
    stream, kept, peak = memory_of(
        lambda: server.add_stream("/x", file=big[video], audio=big[audio] if audio else None))
    assert stream.frames
    assert audio is None or stream.audio.frames
    assert kept < SIZE / 10, f"{kept / MEGABYTE:.1f} MB kept for a {SIZE // MEGABYTE} MB file"
    assert peak < SIZE / 4, f"{peak / MEGABYTE:.1f} MB used while loading"


@pytest.mark.parametrize("name, options", [
    ("v.mp4", {}), ("v.ts", {}), ("v.mjpeg", {"fps": 25}),
])
def test_large_files_read_with_pyav(make_server, tmp_path, name, options):
    pytest.importorskip("av")
    path = tmp_path / name
    if name == "v.mjpeg":
        path.write_bytes(b"".join(samples.jpeg_pictures(5, 640, 480)) * 120)
    else:
        samples.write_container(path, frames=100, width=640, height=480, gop=25, noisy=True)
    size = path.stat().st_size
    assert size > 4 * MEGABYTE, "too small to prove anything"
    server = make_server(start=False)
    stream, kept, peak = memory_of(lambda: server.add_stream("/x", file=str(path), **options))
    assert stream.frames
    assert kept < size / 8, f"{kept / MEGABYTE:.1f} MB kept for a {size / MEGABYTE:.1f} MB file"


def test_a_large_file_plays_exactly_from_disk(make_server, big, connect):
    server = make_server()
    server.add_stream("/v", file=big["v.h264"], fps=50)
    client = play(server, connect, start="npt=6.0-")
    got = [depacketize.h264_nals(f) for f in collect(client, 30)]
    assert got == big["frames"][300:330]


def test_looped_and_shared_frames_read_the_same_twice(make_server, big):
    stream = make_server(start=False).add_stream("/v", file=big["v.h264"])
    assert list(stream.frames[0]) == stream.frames[0] == big["frames"][0]
    assert stream.frames[-1] == big["frames"][-1]
    assert stream.frames[1:3] == big["frames"][1:3]
    with pytest.raises(IndexError):
        stream.frames[600]


@pytest.mark.parametrize("name", ["v.h264", "a.al", "a.opus"])
def test_removing_the_stream_lets_go_of_the_file(make_server, write, tmp_path, name):
    video = write("v.h264", samples.annexb([n for f in samples.h264_frames(20) for n in f]))
    options = {}
    if name != "v.h264":
        data = samples.ogg_opus(samples.opus_packets(20)) if name == "a.opus" else bytes(1600)
        options["audio"] = write(name, data)
    server = make_server()
    server.add_stream("/x", file=video, **options)
    server.remove_stream("/x")

    def free():                        # Windows refuses to delete a mapped file
        gc.collect()
        try:
            (tmp_path / name).unlink(missing_ok=True)
        except PermissionError:
            return False
        return True

    wait_for(free, what="the file to be released")


# ---------------------------------------------------------------- the store itself
def test_slices(write):
    data = map_file(write("x", b"abcdefghij"))
    pieces = Slices(data).cut(1, 9, 3)
    assert (list(pieces), len(pieces), pieces.total) == ([b"bcd", b"efg", b"hi"], 3, 8)
    assert pieces[-1] == b"hi" and pieces[1:] == [b"efg", b"hi"]
    pieces.change = bytes.upper
    assert pieces[0] == b"BCD"


@pytest.mark.parametrize("start, end, size", [(0, 10, 3), (2, 9, 7), (0, 9, 3), (5, 5, 4), (1, 10, 100)])
def test_chunks_match_slicing(write, start, end, size):
    data = map_file(write("x", b"abcdefghij"))
    expected = [b"abcdefghij"[i:min(i + size, end)] for i in range(start, end, size)]
    chunks = Chunks(data, start, end, size)
    assert (list(chunks), len(chunks), chunks.total) == (expected, len(expected), end - start)
    assert chunks[1:] == expected[1:]
    for index in (len(expected), -len(expected) - 1):
        with pytest.raises(IndexError):
            chunks[index]


def test_frames_group_pieces(write):
    pieces = Slices(map_file(write("x", b"abcdef"))).cut(0, 6, 1)
    frames = Frames(pieces)
    frames.add(2)
    frames.add(4)
    assert list(frames) == [[b"a", b"b"], [b"c", b"d", b"e", b"f"]]
    assert frames[-2] == frames[0]
    for index in (2, -3):
        with pytest.raises(IndexError):
            frames[index]


def test_spool():
    spool = Spool()
    for piece in (b"one", b"", b"three"):
        spool.add(piece)
    data = spool.close()
    assert list(spool.pieces) == [b"one", b"", b"three"] and data[:] == b"onethree"


def test_empty_files_and_spools(write):
    assert map_file(write("x", b"")) == b""
    assert Spool().close() == b""


# ---------------------------------------------------------------- containers are read in place
CONTAINERS = [("v.mp4", {}), ("v.mkv", {}), ("v.mp4", {"bframes": 2}), ("v.mkv", {"video": "libx265"}),
              ("v.mkv", {"audio": "libopus"}), ("v.mp4", {"audio": "libmp3lame"})]


@pytest.mark.parametrize("name, options", CONTAINERS)
def test_container_frames_come_from_the_file_itself(make_server, tmp_path, monkeypatch, name, options):
    pytest.importorskip("av")
    from rtsp_server import media
    path = str(samples.write_container(tmp_path / name, noisy=True, **options))
    stream = make_server(start=False).add_stream("/in_place", file=path)
    video, audio = stream.frames.pieces, stream.audio.frames
    assert video.copied < video.total / 50, "video was copied instead of read in place"
    assert audio.copied == 0

    # Pretend nothing can be found, so that everything is copied: the result
    # must be the same, byte for byte
    monkeypatch.setattr(media._Finder, "__call__", lambda self, raw, position: -1)
    copy = make_server(start=False).add_stream("/copied", file=path)
    assert copy.frames.pieces.copied > copy.frames.pieces.total / 2
    assert list(stream.frames) == list(copy.frames)
    assert list(audio) == list(copy.audio.frames)
    assert (stream.keyframes, stream.parameter_sets) == (copy.keyframes, copy.parameter_sets)


def test_frames_that_share_a_block_are_each_found():
    """MKV "lacing" gives several sound frames one position."""
    from rtsp_server.media import _Finder
    frames = [bytes([n]) * 3000 for n in (1, 1, 2, 1)]       # two are identical
    data = b"header" + b"".join(frames)
    find = _Finder(data)
    assert [find(frame, 0) for frame in frames] == [6, 3006, 6006, 9006]
    assert find(b"absent", 0) == -1
    assert find(frames[0], None) == -1


def test_unsupported_sound_is_refused_before_the_video_is_read(make_server, tmp_path, monkeypatch):
    pytest.importorskip("av")
    from rtsp_server import media
    path = str(samples.write_container(tmp_path / "v.mp4", audio="ac3"))
    monkeypatch.setattr(media, "split_nals", lambda data: pytest.fail("the video was read first"))
    with pytest.raises(ValueError, match="unsupported audio codec"):
        make_server(start=False).add_stream("/x", file=path)


def test_repeated_copies_are_written_once(write):
    from rtsp_server.store import Index
    index = Index(map_file(write("x", b"abcdef")))
    for piece, at in ((b"settings", -1), (b"cd", 2), (b"settings", -1), (b"other", -1)):
        index.take(piece, at)
    index.close()
    assert list(index) == [b"settings", b"cd", b"settings", b"other"]
    assert index.copied == len(b"settings" + b"other")


# ---------------------------------------------------------------- reading from disk
@pytest.mark.parametrize("start, end", [(0, None), (BLOCK - 1, None), (BLOCK, None), (BLOCK - 2, BLOCK + 1),
                                        (0, BLOCK + 1), (BLOCK * 2, None), (10, 10)])
def test_reader_searches_like_bytes(write, start, end):
    data = bytearray(BLOCK * 3)
    for at in (0, BLOCK - 2, BLOCK * 2 - 1, BLOCK * 3 - 3):     # two lie across an edge
        data[at:at + 3] = b"\x00\x00\x01"
    data[BLOCK + 5:BLOCK * 2 + 9] = bytes([7]) * (BLOCK + 4)    # longer than a block
    data = bytes(data)
    reader = map_file(write("x", data))
    for wanted in (b"\x00\x00\x01", bytes([7]) * (BLOCK + 4), b"absent"):
        assert reader.find(wanted, start, end) == data.find(wanted, start, end)


def test_reader_slices_like_bytes(write):
    data = bytes(range(251)) * 3000
    reader = map_file(write("x", data))
    assert len(reader) == len(data)
    edges = [0, 1, BLOCK - 1, BLOCK, BLOCK + 1, BLOCK * 3, len(data) - 1, len(data), len(data) + 5]
    for a in edges:
        for b in edges:
            assert reader[a:b] == data[a:b], (a, b)
    for index in (0, BLOCK, -1, len(data) - 1):
        assert reader[index] == data[index]
    with pytest.raises(IndexError):
        reader[len(data)]
    for number in range(40):           # more blocks than are kept
        assert reader[number * BLOCK % len(data):][:5] == data[number * BLOCK % len(data):][:5]


MEASURE = """
import sys
from rtsp_server import RTSPServer

def peak():                            # the most memory this process has had, in bytes
    if sys.platform == "linux":        # ru_maxrss would start at the parent's peak
        with open("/proc/self/status") as status:
            return next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmHWM:"))
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in ("peak", "now", "a", "b", "c", "d", "e", "f")]
    counters = Counters(cb=ctypes.sizeof(Counters))
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(kernel.GetCurrentProcess()),
                                             ctypes.byref(counters), counters.cb)
    return counters.peak

server = RTSPServer()
try:
    import av                          # its own memory is not the file's
except ImportError:
    pass
def play(path, file):
    for frame in server.add_stream(path, file=file).frames:   # as playing all of it would
        pass
play("/warm", sys.argv[2])             # nor what FFmpeg loads on first use
before = peak()
play("/x", sys.argv[1])
print(peak() - before)
"""


@pytest.mark.parametrize("name", ["v.h264", "v.ts", "v.mp4", "v.mkv"])
def test_the_whole_process_stays_small(tmp_path, name):
    """Counts all of the process's memory, including pages of mapped files."""
    if name != "v.h264":
        pytest.importorskip("av")
    path, small = tmp_path / name, tmp_path / ("small_" + name)
    if name == "v.h264":
        nals = [samples.H264_SPS, samples.H264_PPS, b"\x65\x88" + b"\x55" * 40000]
        path.write_bytes(samples.annexb(nals) * 1000)      # quick to make
        small.write_bytes(samples.annexb(nals))
    else:
        samples.write_container(path, frames=150, width=640, height=480, gop=25, noisy=True)
        samples.write_container(small, frames=2, width=640, height=480, noisy=True)
    size = path.stat().st_size
    assert size > 25 * MEGABYTE, "too small to prove anything"
    result = subprocess.run([sys.executable, "-c", MEASURE, str(path), str(small)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    grew = int(result.stdout)
    # FFmpeg needs some memory of its own, however large the file. A mapped file
    # would add all of it, which is more than this.
    assert grew < 20 * MEGABYTE, f"grew by {grew / MEGABYTE:.0f} MB for a {size / MEGABYTE:.0f} MB file"


# ---------------------------------------------------------------- the quick way of indexing
@pytest.mark.parametrize("name, options", [
    ("v.mp4", {}), ("v.mkv", {}), ("v.mp4", {"bframes": 2}), ("v.mkv", {"bframes": 2}),
    ("v.mp4", {"video": "libx265"}), ("v.mkv", {"video": "libx265"}), ("v.mp4", {"gop": 1}),
])
def test_quick_indexing_matches_ffmpegs_filter(make_server, tmp_path, monkeypatch, name, options):
    """Reading NAL lengths ourselves must give what FFmpeg's conversion gives."""
    pytest.importorskip("av")
    from rtsp_server import media
    path = str(samples.write_container(tmp_path / name, noisy=True, **options))
    quick = make_server(start=False).add_stream("/quick", file=path)
    monkeypatch.setattr(media, "_length_size", lambda codec, settings: None)
    filtered = make_server(start=False).add_stream("/filtered", file=path)
    assert quick.keyframes == filtered.keyframes
    assert quick.parameter_sets == filtered.parameter_sets
    assert [quick.shown_at(i) for i in range(len(quick.frames))] \
        == [filtered.shown_at(i) for i in range(len(filtered.frames))]
    keyframes = set(quick.keyframes)
    for number, (ours, theirs) in enumerate(zip(quick.frames, filtered.frames, strict=True)):
        if number in keyframes:        # FFmpeg may leave out settings it has just sent
            assert ours[len(ours) - len(theirs):] == theirs
            assert set(quick.parameter_sets) <= set(ours)
        else:
            assert ours == theirs


@pytest.mark.parametrize("packet, spans", [
    (b"\x00\x00\x00\x02ab\x00\x00\x00\x01c", [(4, 2), (10, 1)]),
    (b"\x00\x00\x00\x04ab\x00\x00", [(4, 2)]),              # trailing zeros are cut
    (b"\x00\x00\x00\x00\x00\x00\x00\x01c", [(8, 1)]),       # an empty one is skipped
    (b"\x00\x00\x00\x09ab", None),                          # longer than the packet
    (b"\x00\x00\x00\x01a\x00", None),                       # something left over
])
def test_nal_lengths(packet, spans):
    from rtsp_server.media import _nal_spans
    assert _nal_spans(packet, 4) == spans


def test_finder_looks_again_when_the_gap_changes(write):
    from rtsp_server.media import _Finder
    first, second = samples.filler(100, 1), samples.filler(100, 90)
    data = map_file(write("x", b"." * 10 + first + b"." * 40 + b"-" * 7 + second))
    find = _Finder(data)
    assert find(first, 4) == 10        # 6 past its position
    assert find(second, 150) == 157    # 7 past: the guess is wrong
    assert find(second[:-1] + b"?", 150) == -1


# ---------------------------------------------------------------- held in memory, if asked
@pytest.mark.parametrize("name, options", [
    ("v.h264", None), ("v.mjpeg", None), ("v.ts", {}), ("v.mp4", {}), ("v.mkv", {"audio": "libopus"}),
    ("v.mkv", {"audio": "pcm_s16le"}),
])
def test_in_memory_holds_the_same_and_lets_go_of_the_file(make_server, tmp_path, name, options):
    path = tmp_path / name
    if name == "v.h264":
        path.write_bytes(samples.annexb([n for f in samples.h264_frames(30) for n in f]))
    else:
        pytest.importorskip("av")
        if name == "v.mjpeg":
            path.write_bytes(b"".join(samples.jpeg_pictures()))
        else:
            samples.write_container(path, **options)
    server = make_server(start=False)
    disk = server.add_stream("/disk", file=str(path))
    memory = server.add_stream("/memory", file=str(path), in_memory=True)
    frames = list(disk.frames)
    sound = list(disk.audio.frames) if disk.audio else None
    assert frames and list(memory.frames) == frames
    assert (list(memory.audio.frames) if memory.audio else None) == sound
    assert (memory.keyframes, memory.duration) == (disk.keyframes, disk.duration)
    server.remove_stream("/disk")
    del disk
    gc.collect()
    path.unlink()                      # nothing holds it open
    assert list(memory.frames) == frames


def test_in_memory_lasts_only_for_that_stream(make_server, write):
    from rtsp_server.store import FileData
    path = write("v.h264", samples.annexb([n for f in samples.h264_frames(5) for n in f]))
    server = make_server(start=False)
    server.add_stream("/a", file=str(path), in_memory=True)
    with pytest.raises(FileNotFoundError):
        server.add_stream("/b", file="nothing.h264", in_memory=True)
    assert isinstance(map_file(path), FileData)
