"""Small media made in code, so the tests need no files of their own.

The raw H.264, H.265 and audio bytes are not real pictures or sound: the server
never decodes them, and made-up bytes let every one be compared exactly.
"""
import random
import struct
from fractions import Fraction

START = b"\x00\x00\x00\x01"


def filler(size: int, seed: int = 0) -> bytes:
    """Recognisable bytes with no zeros, so no start code appears inside."""
    return bytes((seed + i * 7) % 251 + 1 for i in range(size))


# ---------------------------------------------------------------- H.264 / H.265
H264_SPS = bytes.fromhex("6742001fab40501ec8")
H264_PPS = bytes.fromhex("68ce3c80")
H265_VPS = bytes.fromhex("40010c01ffff0160")
H265_SPS = bytes.fromhex("4201010160000003")
H265_PPS = bytes.fromhex("4401c172b46240")


def h264_frames(count: int = 30, gop: int = 10, size: int = 200) -> list[list[bytes]]:
    """Frames as lists of NAL units. Every gop-th is a keyframe with SPS and PPS."""
    frames = []
    for i in range(count):
        number = bytes([i // 251 + 1, i % 251 + 1])     # makes every frame unique
        if i % gop == 0:
            frames.append([H264_SPS, H264_PPS, b"\x65\x88" + filler(size * 10, i) + number])
        else:
            frames.append([b"\x41\x9a" + filler(size, i) + number])
    return frames


def h265_frames(count: int = 30, gop: int = 10, size: int = 200) -> list[list[bytes]]:
    frames = []
    for i in range(count):
        if i % gop == 0:
            frames.append([H265_VPS, H265_SPS, H265_PPS, b"\x26\x01\xaf" + filler(size * 10, i)])
        else:
            frames.append([b"\x02\x01\xd0" + filler(size, i)])
    return frames


def annexb(nals: list[bytes]) -> bytes:
    return b"".join(START + nal for nal in nals)


# ---------------------------------------------------------------- audio
def adts(payload: bytes, rate_index: int = 3, channels: int = 2, object_type: int = 2,
         checksum: bool = False) -> bytes:
    """One AAC frame with its ADTS header."""
    header = 9 if checksum else 7
    size = header + len(payload)
    head = bytes([
        0xFF, 0xF0 if checksum else 0xF1,
        (object_type - 1) << 6 | rate_index << 2 | channels >> 2,
        (channels & 3) << 6 | size >> 11,
        size >> 3 & 0xFF,
        (size & 7) << 5 | 0x1F,
        0xFC,
    ])
    return head + (b"\x00\x00" if checksum else b"") + payload


def aac_frames(count: int = 40, size: int = 100) -> list[bytes]:
    return [filler(size + i % 7, i + 3) for i in range(count)]


def wav(data: bytes, rate: int = 8000, channels: int = 1, bits: int = 16,
        kind: int = 1, extra_chunk: bool = False) -> bytes:
    block = channels * bits // 8
    body = b"WAVE"
    if extra_chunk:                    # odd size, so it is padded
        body += b"LIST" + struct.pack("<I", 3) + b"abc\x00"
    body += b"fmt " + struct.pack("<IHHIIHH", 16, kind, channels, rate, rate * block, block, bits)
    body += b"data" + struct.pack("<I", len(data)) + data + b"\x00" * (len(data) % 2)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def ogg_page(segments: list[bytes], serial: int, number: int, header_type: int = 0) -> bytes:
    """One Ogg page holding whole packets."""
    table = bytearray()
    for packet in segments:
        table += b"\xff" * (len(packet) // 255) + bytes([len(packet) % 255])
    return (b"OggS\x00" + bytes([header_type]) + bytes(8) + struct.pack("<II", serial, number)
            + bytes(4) + bytes([len(table)]) + bytes(table) + b"".join(segments))


def opus_head(channels: int = 2, mapping: int = 0) -> bytes:
    return b"OpusHead\x01" + bytes([channels]) + bytes(8) + bytes([mapping])


def opus_packets(count: int = 40, size: int = 60) -> list[bytes]:
    """20 ms packets: the first byte 0xF8 says "20 ms, one frame"."""
    return [b"\xf8" + filler(size + i % 5, i) for i in range(count)]


def ogg_opus(packets: list[bytes], channels: int = 2, serial: int = 7) -> bytes:
    pages = [ogg_page([opus_head(channels)], serial, 0, 2),
             ogg_page([b"OpusTags" + bytes(8)], serial, 1)]
    pages += [ogg_page([packet], serial, n + 2) for n, packet in enumerate(packets)]
    return b"".join(pages)


# ---------------------------------------------------------------- made with PyAV
def _picture(av, width: int, height: int, pix_fmt: str, shade: int, noise=None):
    frame = av.VideoFrame(width, height, pix_fmt)
    for number, plane in enumerate(frame.planes):
        if noise:                      # hardly compresses, for large files
            plane.update(noise.randbytes(plane.line_size * plane.height))
            continue
        line = bytes((x * 3 + shade * (number + 1)) % 200 + 20 for x in range(plane.line_size))
        plane.update(line * plane.height)
    return frame


def write_container(path, video: str = "libx264", audio: str | None = "aac", frames: int = 50,
                    fps: int = 25, width: int = 160, height: int = 128, gop: int = 10,
                    bframes: int = 0, audio_rate: int = 48000, layout: str = "stereo",
                    audio_format: str | None = None, noisy: bool = False):
    """A real, decodable file with pictures and (optionally) silence."""
    import av

    with av.open(str(path), "w") as out:
        picture = out.add_stream(video, rate=fps)
        context = picture.codec_context
        context.width, context.height = width, height
        context.pix_fmt = "yuvj420p" if video == "mjpeg" else "yuv420p"
        if video in ("libx264", "libx265"):
            context.gop_size = gop
            context.max_b_frames = bframes
        if video == "mjpeg":           # RTP needs the standard tables and no restart markers
            context.options = {"huffman": "default"}
            context.thread_count = 1   # more threads add restart markers
        elif video == "libx264":       # no extra keyframes: only every gop-th
            context.options = {"sc_threshold": "0"}
        elif video == "libx265":
            context.options = {"x265-params": f"scenecut=0:keyint={gop}:min-keyint={gop}:log-level=error"}
        sound = None
        if audio:
            sound = out.add_stream(audio, rate=audio_rate, layout=layout)
        noise = random.Random(1) if noisy else None
        for i in range(frames):
            frame = _picture(av, width, height, picture.codec_context.pix_fmt, i * 3, noise)
            frame.pts, frame.time_base = i, Fraction(1, fps)
            out.mux(picture.encode(frame))
        out.mux(picture.encode(None))
        if sound:
            context = sound.codec_context
            context.open(strict=False)
            size = context.frame_size or 960
            form = audio_format or context.format.name
            for start in range(0, audio_rate * frames // fps, size):
                chunk = av.AudioFrame(format=form, layout=layout, samples=size)
                for plane in chunk.planes:
                    plane.update(bytes(plane.buffer_size))
                chunk.sample_rate, chunk.pts = audio_rate, start
                chunk.time_base = Fraction(1, audio_rate)
                out.mux(sound.encode(chunk))
            out.mux(sound.encode(None))
    return path


def jpeg_pictures(count: int = 10, width: int = 160, height: int = 128,
                  huffman: str = "default", threads: int = 1) -> list[bytes]:
    """Baseline JPEGs, with the standard Huffman tables unless asked otherwise."""
    import av

    context = av.CodecContext.create("mjpeg", "w")
    context.width, context.height, context.pix_fmt = width, height, "yuvj420p"
    context.time_base = Fraction(1, 25)
    context.options = {"huffman": huffman}
    context.thread_count = threads     # more than one adds restart markers
    out = []
    for i in range(count):
        frame = _picture(av, width, height, "yuvj420p", i * 11)
        frame.pts = i
        out += [bytes(packet) for packet in context.encode(frame)]
    out += [bytes(packet) for packet in context.encode(None)]
    return out
