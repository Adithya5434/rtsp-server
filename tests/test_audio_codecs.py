"""Reading audio files and packing audio into RTP."""
import pytest

import depacketize
import samples
from rtsp_client import parse_rtp
from rtsp_server.codecs import aac, adpcm, g711, mp3, opus, pcm
from rtsp_server.rtp import MAX_PAYLOAD, RTPSender


def rtp_of(audio, frames, size=MAX_PAYLOAD):
    sender = RTPSender(audio.payload_type, audio.sample_rate)
    out = []
    for frame in frames:
        pieces = audio.packets(frame, size)
        for i, piece in enumerate(pieces):
            marker = audio.marks_frames and i == len(pieces) - 1
            out.append(parse_rtp(sender.packet(piece, 0, marker), 1))
    return out


def check_timeline(audio):
    """start() and index_at() must agree for every frame."""
    assert audio.index_at(0) == 0
    for i in range(len(audio.frames)):
        assert audio.index_at(audio.start(i)) == i
        assert audio.index_at(audio.start(i) + 1e-4) == i + 1
    assert audio.start(0) == 0


# ---------------------------------------------------------------- AAC
def test_aac_parse():
    payloads = samples.aac_frames(12)
    audio, used = aac.parse(b"".join(map(samples.adts, payloads)))
    assert audio.frames == payloads
    assert used == sum(len(p) + 7 for p in payloads)
    assert (audio.sample_rate, audio.channels, audio.config) == (48000, 2, bytes.fromhex("1190"))
    assert audio.duration == pytest.approx(12 * 1024 / 48000)
    check_timeline(audio)


def test_aac_header_with_checksum_and_other_rate():
    audio, _ = aac.parse(samples.adts(b"abc", rate_index=8, channels=1, checksum=True))
    assert (audio.frames, audio.sample_rate, audio.channels) == ([b"abc"], 16000, 1)


def test_aac_ignores_a_cut_off_last_frame():
    data = samples.adts(b"whole") + samples.adts(b"cut off")[:-2]
    audio, used = aac.parse(data)
    assert audio.frames == [b"whole"] and used == len(samples.adts(b"whole"))


@pytest.mark.parametrize("data", [
    b"", b"nonsense bytes", b"\xff\xf1", samples.adts(b""), samples.adts(b"x", rate_index=15),
    samples.adts(b"x", channels=0), samples.adts(b"x") + b"garbage.",
])
def test_aac_rejects_what_is_not_adts(data):
    with pytest.raises(ValueError):
        aac.parse(data)


def test_aac_load_error_names_the_file(write):
    with pytest.raises(ValueError, match="bad.aac"):
        aac.load(write("bad.aac", b"not audio at all"))


@pytest.mark.parametrize("length", [1, 1395, 1396, 1397, 4000])
def test_aac_packets(length):
    audio = aac.AACAudio(48000, 2, b"\x11\x90", [])
    frame = samples.filler(length)
    packets = rtp_of(audio, [frame])
    assert all(len(p.payload) <= MAX_PAYLOAD for p in packets)
    assert depacketize.aac(packets) == [frame]


def test_aac_sdp():
    lines = aac.AACAudio(44100, 1, bytes.fromhex("1208"), []).sdp_lines()
    assert lines[0] == "a=rtpmap:97 MPEG4-GENERIC/44100/1"
    assert "config=1208" in lines[1] and "mode=AAC-hbr" in lines[1]


# ---------------------------------------------------------------- G.711
@pytest.mark.parametrize("codec, number", [("pcmu", 0), ("pcma", 8)])
def test_g711(codec, number):
    data = samples.filler(160 * 5 + 33)
    audio = g711.parse(data, codec)
    assert b"".join(audio.frames) == data
    assert [len(f) for f in audio.frames] == [160] * 5 + [33]
    assert audio.payload_type == number and not audio.marks_frames
    assert audio.duration == pytest.approx(len(data) / 8000)
    assert audio.sdp_lines()[0] == f"a=rtpmap:{number} {codec.upper()}/8000"
    check_timeline(audio)


def test_g711_empty_file(write):
    with pytest.raises(ValueError):
        g711.load(write("e.al", b""), "pcma")


# ---------------------------------------------------------------- G.722 / G.726
@pytest.mark.parametrize("codec, per_packet", [
    ("g722", 160), ("g726-16", 40), ("g726-24", 60), ("g726-32", 80), ("g726-40", 100)])
def test_adpcm(codec, per_packet):
    data = samples.filler(per_packet * 4)
    audio = adpcm.parse(data, codec)
    assert b"".join(audio.frames) == data
    assert {len(f) for f in audio.frames} == {per_packet}
    assert audio.duration == pytest.approx(0.08)
    assert audio.payload_type == (9 if codec == "g722" else 97)
    assert audio.sdp_lines() == [f"a=rtpmap:{audio.payload_type} {codec.upper()}/8000"]
    check_timeline(audio)


@pytest.mark.parametrize("codec, bad", [("g726-24", 4), ("g726-40", 7)])
def test_adpcm_needs_whole_samples(codec, bad, write):
    with pytest.raises(ValueError):
        adpcm.parse(bytes(bad), codec)
    audio = adpcm.load(write("x.g726", samples.filler(bad)), codec)   # a file is trimmed
    assert sum(map(len, audio.frames)) * 8 % adpcm.BITS[codec] == 0


@pytest.mark.parametrize("bits", [2, 3, 4, 5])
def test_reorder_reverses_the_sample_order(bits):
    values = [i % (1 << bits) for i in range(16)]
    high_first = b"".join(
        sum(v << bits * (7 - i) for i, v in enumerate(values[g:g + 8])).to_bytes(bits, "big")
        for g in (0, 8))
    out = adpcm.reorder(high_first, bits)
    number = int.from_bytes(out, "little")
    assert [(number >> bits * i) & ((1 << bits) - 1) for i in range(16)] == values


# ---------------------------------------------------------------- PCM and WAV
@pytest.mark.parametrize("codec, width", [("l16", 2), ("l24", 3)])
@pytest.mark.parametrize("channels, rate", [(1, 8000), (2, 48000), (2, 44100)])
def test_pcm_swaps_bytes_and_fits_packets(codec, width, channels, rate):
    data = samples.filler(width * channels * 3000)
    audio = pcm.parse(data, codec, rate, channels)
    swapped = b"".join(data[i:i + width][::-1] for i in range(0, len(data), width))
    assert b"".join(audio.frames) == swapped
    assert max(map(len, audio.frames)) <= MAX_PAYLOAD
    assert all(len(f) % (width * channels) == 0 for f in audio.frames)
    assert audio.duration == pytest.approx(3000 / rate)
    assert audio.sdp_lines() == [f"a=rtpmap:97 {codec.upper()}/{rate}/{channels}"]
    check_timeline(audio)


def test_pcm_needs_whole_samples():
    with pytest.raises(ValueError):
        pcm.parse(b"abc", "l16", 8000, 2)


@pytest.mark.parametrize("bits, codec", [(16, "l16"), (24, "l24")])
def test_wav(bits, codec, write):
    data = samples.filler(bits // 8 * 2 * 500)
    audio = pcm.load(write("a.wav", samples.wav(data, 44100, 2, bits, extra_chunk=True)))
    assert (audio.codec, audio.sample_rate, audio.channels) == (codec, 44100, 2)
    assert audio.duration == pytest.approx(500 / 44100)


@pytest.mark.parametrize("data", [
    b"", b"RIFF", b"not a wave file at all.....",
    samples.wav(b"\x01\x02", bits=8), samples.wav(b"\x01\x02", kind=6),
    samples.wav(bytes(12), channels=6), samples.wav(bytes(4), rate=10),
    samples.wav(b""),
])
def test_bad_wav(data, write):
    with pytest.raises(ValueError):
        pcm.load(write("bad.wav", data))


# ---------------------------------------------------------------- Opus
@pytest.mark.parametrize("first, samples_in_packet", [
    (0x00, 480), (0x18, 2880), (0x60, 480), (0x68, 960), (0x80, 120), (0x98, 960),
    (0xF8, 960), (0xF9, 1920), (0xFA, 1920),
])
def test_opus_packet_lengths(first, samples_in_packet):
    assert opus.samples(bytes([first, 0, 0])) == samples_in_packet


def test_opus_counted_frames():
    assert opus.samples(bytes([0xFB, 3])) == 2880


@pytest.mark.parametrize("packet", [b"", b"\xfb", b"\xfb\x00", b"\x1b\x30"])
def test_opus_broken_packets(packet):
    with pytest.raises(ValueError):
        opus.samples(packet)


@pytest.mark.parametrize("channels", [1, 2])
def test_ogg_opus_file(channels, write):
    packets = samples.opus_packets(20)
    packets[3] = b"\xf8" + samples.filler(700)     # longer than one Ogg piece
    audio = opus.load(write("a.opus", samples.ogg_opus(packets, channels)))
    assert audio.frames == packets and audio.channels == channels
    assert audio.duration == pytest.approx(0.4)
    assert audio.sdp_lines() == ["a=rtpmap:97 opus/48000/2", f"a=fmtp:97 sprop-stereo={channels - 1}"]
    check_timeline(audio)


def test_ogg_ignores_a_second_stream(write):
    packets = samples.opus_packets(5)
    data = samples.ogg_opus(packets) + samples.ogg_page([b"other stream"], 99, 0, 2)
    assert opus.load(write("a.ogg", data)).frames == packets


def test_ogg_ignores_a_cut_off_page(write):
    packets = samples.opus_packets(5)
    assert opus.load(write("a.opus", samples.ogg_opus(packets)[:-3])).frames == packets[:-1]


@pytest.mark.parametrize("data", [
    b"", b"x" * 100, samples.ogg_opus([]), samples.ogg_opus(samples.opus_packets(2), channels=6),
    samples.ogg_page([b"\x01vorbis" + bytes(30)], 1, 0, 2),
])
def test_bad_ogg(data, write):
    with pytest.raises(ValueError, match="Ogg Opus"):
        opus.load(write("bad.opus", data))


# ---------------------------------------------------------------- MP3
@pytest.mark.parametrize("length", [10, 1396, 1397, 3000])
def test_mp3_packets(length):
    audio = mp3.MP3Audio([], [])
    frame = samples.filler(length)
    packets = rtp_of(audio, [frame])
    assert all(len(p.payload) <= MAX_PAYLOAD and not p.marker for p in packets)
    assert depacketize.mp3(packets) == [frame]


def test_mp3_timeline():
    audio = mp3.MP3Audio([b"a", b"b", b"c"], [0.026, 0.024, 0.026])
    assert audio.duration == pytest.approx(0.076)
    assert audio.sdp_lines() == ["a=rtpmap:14 MPA/90000"]
    check_timeline(audio)


def test_live_mp3_cut_anywhere(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "s.mp3"
    with av.open(str(path), "w") as out:
        stream = out.add_stream("libmp3lame", rate=44100, layout="stereo")
        for start in range(0, 44100, 1152):
            frame = av.AudioFrame(format="s16p", layout="stereo", samples=1152)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.sample_rate, frame.pts = 44100, start
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
    data = path.read_bytes()
    live = mp3.LiveMP3()
    frames = []
    for i in range(0, len(data), 137):
        audio = live.parse(data[i:i + 137])
        frames += audio.frames
        assert audio.duration == pytest.approx(len(audio.frames) * 1152 / 44100)
    assert len(frames) >= 30
    assert all(f[0] == 0xFF and f[1] & 0xE0 == 0xE0 for f in frames[1:])
    assert b"".join(frames[1:]) in data


# ---------------------------------------------------------------- AAC settings in containers
@pytest.mark.parametrize("config, clock, kept", [
    ("1190", 48000, "1190"),
    ("119056e500", 48000, "1190"),                 # AAC-LC with a note that SBR follows
    ("2b318800", 24000, "2b318800"),               # HE-AAC 5.1, as films often have
    ("eb8a0800", 22050, "eb8a0800"),               # HE-AAC with parametric stereo
])
def test_aac_container_settings(config, clock, kept):
    assert aac.stream_config(bytes.fromhex(config)) == (clock, bytes.fromhex(kept))


@pytest.mark.parametrize("config", [
    "", "11", "0a10", "2b31", "17ff",              # short, AAC Main, cut off, bad rate
    "2b319000",                                    # "HE" on top of something else
])
def test_aac_settings_that_cannot_be_sent(config):
    with pytest.raises(ValueError):
        aac.stream_config(bytes.fromhex(config))
