"""Reads MP4, MKV and other container files with PyAV (an optional extra).

A container holds already encoded video and audio; nothing is converted here.
"""
from dataclasses import dataclass

from .codecs import aac, adpcm, g711, mp3, opus, pcm
from .codecs.h264 import split_nals

EXTENSIONS = (".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi")
VIDEO_CODECS = {"h264": "h264", "hevc": "h265", "mjpeg": "mjpeg"}   # FFmpeg's -> ours
PCM_CODECS = {"pcm_s16le": "l16", "pcm_s24le": "l24"}
G711_CODECS = {"pcm_alaw": "pcma", "pcm_mulaw": "pcmu"}


@dataclass
class Media:
    codec: str                         # "h264", "h265" or "mjpeg"
    frames: list[list[bytes]]          # NAL units (MJPEG: one JPEG), in decode order
    shown: list[float]                 # when each frame is displayed, in seconds
    sent: list[float]                  # when to send it: never later than shown
    duration: float
    audio: object = None               # one of the audio classes, or None


def _import_av():
    try:
        import av
    except ImportError:
        raise ImportError('reading this file needs PyAV: pip install "rtsp-server[files]"') from None
    return av


def load_audio(file: str):
    """The sound of an MP3, WAV or similar file, as one of the audio classes."""
    av = _import_av()
    with av.open(file) as container:
        if not container.streams.audio:
            raise ValueError(f"no audio in {file}")
        sound = container.streams.audio[0]
        packets, lengths = [], []
        for packet in container.demux(sound):
            if packet.size:
                packets.append(bytes(packet))
                lengths.append(float((packet.duration or 0) * packet.time_base))
        if not packets:
            raise ValueError(f"no audio in {file}")
        return _audio(sound.codec_context, packets, lengths, file)


def load(file: str, with_audio: bool = True) -> Media:
    av = _import_av()

    with av.open(file) as container:
        if not container.streams.video:
            raise ValueError(f"no video in {file}")
        video = container.streams.video[0]
        codec = VIDEO_CODECS.get(video.codec_context.name)
        if codec is None:
            raise ValueError(f"unsupported video codec {video.codec_context.name!r} in {file}; "
                             "convert it to H.264, H.265 or MJPEG")
        sound = container.streams.audio[0] if with_audio and container.streams.audio else None

        # MP4 and MKV keep NAL units with lengths; we need start codes (Annex B)
        converter = None
        if codec != "mjpeg":
            converter = av.BitStreamFilterContext(f"{video.codec_context.name}_mp4toannexb", video)
        frames, shown, packets, lengths = [], [], [], []
        for packet in container.demux([s for s in (video, sound) if s]):
            if not packet.size:
                continue
            if packet.stream.type == "video":
                when = packet.pts if packet.pts is not None else packet.dts
                time = float(when * packet.time_base)
                for converted in converter.filter(packet) if converter else [packet]:
                    nals = split_nals(bytes(converted)) if converter else [bytes(converted)]
                    if nals:
                        frames.append(nals)
                        shown.append(time)
            else:
                start = float(packet.pts * packet.time_base)
                length = float((packet.duration or 0) * packet.time_base)
                if start + length > 0:          # skip the encoder's warm-up
                    packets.append(bytes(packet))
                    lengths.append(length)
        if not frames:
            raise ValueError(f"no video frames in {file}")
        audio = _audio(sound.codec_context, packets, lengths, file) if sound and packets else None

    first = min(shown)
    shown = [time - first for time in shown]
    # B-frames are decoded out of display order. Sending one frame per display
    # slot, early enough that none arrives after it is due, keeps a steady rate.
    slots = sorted(shown)
    delay = max(slot - time for slot, time in zip(slots, shown))
    sent = [slot - delay for slot in slots]
    count = len(frames)
    duration = slots[-1] * count / (count - 1) if count > 1 else 0.04
    return Media(codec, frames, shown, sent, duration, audio)


def _audio(context, packets: list[bytes], lengths: list[float], file: str):
    name, rate, channels = context.name, context.sample_rate, context.channels
    if name in ("aac", "aac_fixed"):
        config = context.extradata
        if not config:                 # already in ADTS form, headers and all
            return aac.parse(b"".join(packets))[0]
        object_type = config[0] >> 3
        index = ((config[0] & 7) << 1) | (config[1] >> 7)
        if object_type != 2 or index >= len(aac.SAMPLE_RATES):
            raise ValueError(f"only AAC-LC audio is supported: {file}")
        return aac.AACAudio(aac.SAMPLE_RATES[index], channels, config[:2], packets)
    if name in ("opus", "libopus") and channels <= 2:
        return opus.OpusAudio(channels, packets)
    if name in G711_CODECS and rate == 8000 and channels == 1:
        return g711.parse(b"".join(packets), G711_CODECS[name])
    if name in ("mp3", "mp3float"):
        return mp3.MP3Audio(packets, lengths)
    if name == "g722" and channels == 1:
        return adpcm.parse(b"".join(packets), "g722")
    if name in ("g726", "g726le") and channels == 1:
        kind = f"g726-{context.bit_rate // 1000}"
        if kind in adpcm.BITS:
            data = b"".join(packets)
            if name == "g726":         # FFmpeg's name for the other bit order
                data = adpcm.reorder(data, adpcm.BITS[kind])
            return adpcm.parse(data[:len(data) - len(data) % adpcm.BITS[kind]], kind)
    if name in PCM_CODECS and channels <= 2:
        return pcm.parse(b"".join(packets), PCM_CODECS[name], rate, channels)
    raise ValueError(f"unsupported audio codec {name!r} in {file}; convert it to AAC or Opus")
