"""MPEG transport streams: cutting, restamping for loops and reading files."""
from fractions import Fraction
from pathlib import Path

import pytest

import samples
from rtsp_server.codecs import mpegts

SIZE = mpegts.PACKET


def ts_packet(pid=256, counter=0, fill=1):
    return bytes([0x47, pid >> 8, pid & 0xFF, 0x10 | counter]) + samples.filler(184, fill)


@pytest.mark.parametrize("step", [1, 50, 187, 188, 189, 1000, 5000])
def test_live_input_cut_anywhere(step):
    data = b"".join(ts_packet(counter=i % 16, fill=i) for i in range(40))
    live = mpegts.Live()
    out = [p for i in range(0, len(data), step) for p in live(data[i:i + step])]
    assert b"".join(out) == data
    assert all(len(p) <= 7 * SIZE and len(p) % SIZE == 0 and p[0] == 0x47 for p in out)


def test_live_input_skips_junk_before_the_first_packet():
    assert b"".join(mpegts.Live()(b"junk" + ts_packet())) == ts_packet()
    assert mpegts.Live()(b"no sync byte here") == []


@pytest.fixture(scope="module")
def ts_file(tmp_path_factory):
    pytest.importorskip("av")
    path = tmp_path_factory.mktemp("ts") / "v.ts"
    return str(samples.write_container(path, frames=75, gop=25, bframes=2))


def test_load(ts_file):
    ts = mpegts.load(ts_file)
    data = Path(ts_file).read_bytes()
    av = pytest.importorskip("av")
    with av.open(ts_file) as container:
        keys = sum(p.is_keyframe for p in container.demux(video=0) if p.size)
    assert b"".join(ts.payloads) == data
    assert all(len(p) <= 7 * SIZE and len(p) % SIZE == 0 for p in ts.payloads)
    assert len(ts.times) == len(ts.payloads)
    assert ts.times == sorted(ts.times) and ts.times[0] >= 0
    assert ts.duration == pytest.approx(3.0, abs=0.1)
    assert ts.times[-1] < ts.duration
    assert len(ts.keyframes) == keys >= 3
    for index in ts.keyframes:         # each starting point begins with the table (PID 0)
        first = ts.payloads[index]
        assert (first[1] & 0x1F) << 8 | first[2] == 0


@pytest.mark.parametrize("data", [b"", b"x" * 1000, ts_packet() + b"x" * 188])
def test_load_rejects_other_files(data, write):
    pytest.importorskip("av")
    with pytest.raises(ValueError):
        mpegts.load(write("bad.ts", data))


def read_times(data, tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "joined.ts"
    path.write_bytes(data)
    out = {}
    with av.open(str(path), format="mpegts") as container:
        for packet in container.demux():
            if packet.size:
                assert not packet.is_corrupt, "restamped stream has damaged packets"
                out.setdefault(packet.stream.type, []).append(Fraction(packet.dts) * packet.time_base)
    return out


def test_restamp_carries_on_across_loops(ts_file, tmp_path):
    ts = mpegts.load(ts_file)
    passes = [ts.payloads] + [
        [mpegts.restamp(p, n, ts.duration, ts.counts) for p in ts.payloads] for n in (1, 2)]
    data = b"".join(p for one in passes for p in one)

    # every PID's counter goes up by one for each packet that has data
    counters = {}
    for i in range(0, len(data), SIZE):
        pid = (data[i + 1] & 0x1F) << 8 | data[i + 2]
        if data[i + 3] & 0x10:
            number = data[i + 3] & 0x0F
            if pid in counters:
                assert number == (counters[pid] + 1) % 16, f"counter jumped on PID {pid}"
            counters[pid] = number

    once = read_times(b"".join(ts.payloads), tmp_path)
    thrice = read_times(data, tmp_path)
    for kind, times in thrice.items():
        assert len(times) == 3 * len(once[kind])
        assert all(b > a for a, b in zip(times, times[1:])), f"{kind} time went back"


def test_restamp_wraps_the_33_bit_clock():
    header = bytes([0x47, 0x41, 0x00, 0x30, 7, 0x10])
    clock = (((1 << 33) - 1) << 15).to_bytes(6, "big")
    packet = header + clock + bytes(SIZE - 12)
    out = mpegts.restamp(packet, 1, 1 / 90000 * 2, {})
    assert int.from_bytes(out[6:12], "big") >> 15 == 1


@pytest.mark.parametrize("step", [200, 1000, 5000])
def test_live_input_that_starts_inside_a_packet(step):
    def packet(i):                     # a sync byte inside too, at a changing place
        body = bytearray(bytes([1]) * 184)
        body[40 + i % 7] = 0x47
        return bytes([0x47, 1, 0, 0x10 | i % 16]) + bytes(body)

    data = b"".join(map(packet, range(40)))
    live = mpegts.Live()
    out = b"".join(p for i in range(30, len(data), step) for p in live(data[i:i + step]))
    assert out == data[SIZE:]


def test_live_input_recovers_after_lost_bytes():
    packets = [ts_packet(counter=i % 16) for i in range(20)]
    live = mpegts.Live()
    out = b"".join(live(b"".join(packets[:5]) + packets[5][:100] + b"".join(packets[6:])))
    assert out.endswith(b"".join(packets[8:]))
    assert len(out) % SIZE == 0
