"""Reads MP4, MKV and other container files with PyAV (an optional extra).

A container holds already encoded video and audio; nothing is converted here.
"""
from dataclasses import dataclass

from .codecs import aac, adpcm, g711, h264, h265, mp3, opus, pcm
from .codecs.h264 import split_nals
from .store import Chunks, Frames, Index, Slices, Spool, map_file

EXTENSIONS = (".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi")
VIDEO_CODECS = {"h264": "h264", "hevc": "h265", "mjpeg": "mjpeg"}   # FFmpeg's -> ours
PCM_CODECS = {"pcm_s16le": "l16", "pcm_s24le": "l24"}
G711_CODECS = {"pcm_alaw": "pcma", "pcm_mulaw": "pcmu"}


@dataclass
class Media:
    codec: str                         # "h264", "h265" or "mjpeg"
    frames: Frames                     # NAL units (MJPEG: one JPEG), in decode order
    shown: list[float]                 # when each frame is displayed, in seconds
    sent: list[float]                  # when to send it: never later than shown
    duration: float
    keyframes: list[int]               # frames where playing can start
    sets: dict[int, bytes]             # the first parameter set of each type
    audio: object = None               # one of the audio classes, or None


def _import_av():
    try:
        import av
    except ImportError:
        raise ImportError('reading this file needs PyAV: pip install "rtsp-server[files]"') from None
    return av


class _Finder:
    """Finds each packet of one track in the file it came from."""

    # Room for a container's own headers, and for other frames in the same block
    ROOM = 4096
    HEAD = 32                          # bytes to search for; the rest is compared
    WINDOW = 1024 * 1024               # read from the file this much at a time
    BEHIND = 128 * 1024                # positions do not only go forward

    def __init__(self, data):
        self.data = data
        self.position = None           # of the last packet, and where it ended
        self.end = 0
        self.gap = 0                   # from a packet's position to its data
        self._window, self._start = b"", 0

    def _read(self, start: int, end: int) -> int:
        """Make sure the window holds start to end; returns where start is in it."""
        if start < self._start or end > self._start + len(self._window):
            self._start = max(0, start - self.BEHIND)
            size = max(self.WINDOW, end - self._start)
            self._window = b""          # do not hold the old one while reading
            self._window = self.data[self._start:self._start + size]
        return start - self._start

    def __call__(self, raw: bytes, position: int | None) -> int:
        """Where raw lies in the file, or -1 if it is not there unchanged."""
        if position is None or position < 0:
            return -1
        # MKV can put several sound frames in one block, all with one position
        together = position == self.position
        start = self.end if together else position
        base = self._read(start, start + len(raw) + self.ROOM)
        window = self._window
        # Usually the data starts as far past the position as last time
        found = base if together else base + self.gap
        if not window.startswith(raw, found):
            head, stop = raw[:self.HEAD], base + len(raw) + self.ROOM
            found = window.find(head, base, stop)
            while found >= 0 and not window.startswith(raw, found):
                found = window.find(head, found + 1, stop)
        self.position = position
        if found < 0:
            self.end = start
            return -1
        if not together:
            self.gap = found - base
        at = self._start + found
        self.end = at + len(raw)
        return at


def _length_size(codec: str, settings: bytes) -> int | None:
    """Bytes in the length before each NAL unit in MP4 and MKV; None otherwise."""
    at = {"h264": 4, "h265": 21}.get(codec)
    if at is None or len(settings) <= at + 1 or settings[0] != 1:
        return None
    return (settings[at] & 3) + 1


def _nal_spans(packet: bytes, length_size: int) -> list[tuple[int, int]] | None:
    """(start, size) of each NAL unit in a packet; None if the lengths are wrong."""
    spans, start, end = [], 0, len(packet)
    while start + length_size <= end:
        size = int.from_bytes(packet[start:start + length_size], "big")
        start += length_size
        after = start + size
        if after > end:
            return None
        while size and packet[start + size - 1] == 0:     # as split_nals() does
            size -= 1
        if size:
            spans.append((start, size))
        start = after
    return spans if start == end else None


def _starts_pictures(codec: str, header: int) -> bool:
    """Is this a picture that needs the decoder settings in front of it?"""
    if codec == "h264":
        return header & 0x1F == 5                         # IDR
    return 16 <= (header >> 1) & 0x3F <= 23               # any H.265 random access


class _Sound:
    """Gathers a file's sound, checking first that the server can send it.

    Codecs sent packet by packet are read from the file itself. The others are
    cut into new pieces, so they are copied into one run of bytes.
    """

    def __init__(self, context, data, file: str):
        self.context, self.file = context, file
        self.lengths = []
        self.clock = self.config = None
        name = context.name
        if name in ("aac", "aac_fixed") and context.extradata:
            try:
                self.clock, self.config = aac.stream_config(context.extradata)
            except ValueError as error:
                raise ValueError(f"{error}: {file}") from None
        elif not (name in ("aac", "aac_fixed", "mp3", "mp3float", "g722")
                  or name in ("opus", "libopus") and context.channels <= 2
                  or name in G711_CODECS and context.sample_rate == 8000 and context.channels == 1
                  or name in ("g726", "g726le") and context.channels == 1
                  and f"g726-{context.bit_rate // 1000}" in adpcm.BITS
                  or name in PCM_CODECS and context.channels <= 2):
            raise ValueError(f"unsupported audio codec {name!r} in {file}; "
                             "convert it to AAC or Opus")
        in_place = self.config is not None or name in ("mp3", "mp3float", "opus", "libopus")
        self.sink = Index(data) if in_place else Spool()
        self.find = _Finder(data) if in_place else None

    def add(self, raw: bytes, position: int | None, length: float) -> None:
        if self.find:
            self.sink.take(raw, self.find(raw, position))
        else:
            self.sink.add(raw)
        self.lengths.append(length)

    def finish(self):
        """The audio class for what was added."""
        context, sink = self.context, self.sink
        data = sink.close()
        name, rate, channels = context.name, context.sample_rate, context.channels
        packets = sink if self.find else sink.pieces
        if self.config is not None:
            return aac.AACAudio(self.clock, channels, self.config, packets)
        if name in ("mp3", "mp3float"):
            return mp3.MP3Audio(packets, self.lengths)
        if name in ("opus", "libopus"):
            return opus.OpusAudio(channels, packets)
        size = sink.size
        if name in ("aac", "aac_fixed"):      # in ADTS form, headers and all
            return aac.parse(data, Slices(data))[0]
        if name in G711_CODECS:
            return g711.G711Audio(G711_CODECS[name], Chunks(data, 0, size, g711.FRAME_SIZE))
        if name == "g722":
            return adpcm.ADPCMAudio("g722", Chunks(data, 0, size, adpcm.packet_size("g722")))
        if name in ("g726", "g726le"):
            kind = f"g726-{context.bit_rate // 1000}"
            bits, change = adpcm.BITS[kind], None
            if name == "g726":         # FFmpeg's name for the other bit order
                change = lambda piece, bits=bits: adpcm.reorder(piece, bits)
            frames = Chunks(data, 0, size - size % bits, adpcm.packet_size(kind), change)
            return adpcm.ADPCMAudio(kind, frames)
        codec = PCM_CODECS[name]
        usable = size - size % (pcm.WIDTHS[codec] * channels)
        return pcm.view(data, 0, usable, codec, rate, channels)


def load_audio(file: str):
    """The sound of an MP3, WAV or similar file, as one of the audio classes."""
    av = _import_av()
    with av.open(file) as container:
        if not container.streams.audio:
            raise ValueError(f"no audio in {file}")
        stream = container.streams.audio[0]
        sound = _Sound(stream.codec_context, map_file(file), file)
        for packet in container.demux(stream):
            if packet.size:
                sound.add(bytes(packet), packet.pos,
                          float((packet.duration or 0) * packet.time_base))
        if not sound.lengths:
            raise ValueError(f"no audio in {file}")
        return sound.finish()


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
        data = map_file(file)
        stream = container.streams.audio[0] if with_audio and container.streams.audio else None
        # Checked now, before the whole of a large file has been read
        sound = _Sound(stream.codec_context, data, file) if stream else None

        # MP4 and MKV keep NAL units behind their lengths. Finding them ourselves is
        # much quicker than converting every packet to start codes (Annex B), which
        # FFmpeg's filter does only for the pictures that need the settings added
        settings = video.codec_context.extradata or b""
        length_size = _length_size(codec, settings)
        filter_name = f"{video.codec_context.name}_mp4toannexb"
        converter = None
        if codec != "mjpeg" and length_size is None:
            converter = av.BitStreamFilterContext(filter_name, video)
        form = {"h264": h264, "h265": h265}.get(codec)
        pieces = Index(data)
        find = _Finder(data)
        frames, shown, keyframes, sets = Frames(pieces), [], [], {}

        def note(nal: bytes) -> None:
            kind = form.nal_type(nal)
            if kind in form.PARAMETER_SETS:
                sets.setdefault(kind, nal)

        # Seconds, worked out with whole numbers: much quicker than with fractions
        scale = {s.index: (s.time_base.numerator, s.time_base.denominator)
                 for s in (video, stream) if s}
        for packet in container.demux([s for s in (video, stream) if s]):
            if not packet.size:
                continue
            raw, position = bytes(packet), packet.pos    # the filter uses up the packet
            over, under = scale[packet.stream.index]
            if packet.stream.type != "video":
                start = packet.pts * over / under
                length = (packet.duration or 0) * over / under
                if start + length > 0:          # skip the encoder's warm-up
                    sound.add(raw, position, length)
                continue
            when = packet.pts if packet.pts is not None else packet.dts
            at = find(raw, position)
            spans = _nal_spans(raw, length_size) if length_size else None
            if spans and not any(_starts_pictures(codec, raw[i]) for i, _ in spans):
                for i, size in spans:           # the usual case: nothing to change
                    if at >= 0:
                        pieces.add(at + i, size)
                    else:
                        pieces.take(raw[i:i + size], -1)
                    if form.nal_type(raw[i:i + 1]) in form.PARAMETER_SETS:
                        note(raw[i:i + size])
                frames.add(len(spans))
                shown.append(when * over / under)
                continue
            # A keyframe, or a packet laid out in another way: let FFmpeg convert it.
            # A new filter each time adds the settings before every keyframe.
            convert = av.BitStreamFilterContext(filter_name, video) if length_size else converter
            where = {raw[i:i + size]: i for i, size in spans or ()}
            for converted in convert.filter(packet) if convert else [None]:
                nals = split_nals(bytes(converted)) if convert else [raw]
                if not nals:
                    continue
                for nal in nals:
                    inside = where.get(nal)
                    if inside is None:          # added by the filter, or not known
                        inside = raw.find(nal)
                    pieces.take(nal, at + inside if at >= 0 and inside >= 0 else -1)
                    if form:
                        note(nal)
                if form is None or any(map(form.is_keyframe, nals)):
                    keyframes.append(len(frames))
                frames.add(len(nals))
                shown.append(when * over / under)
        if not frames:
            raise ValueError(f"no video frames in {file}")
        pieces.close()
        audio = sound.finish() if sound and sound.lengths else None

    first = min(shown)
    shown = [time - first for time in shown]
    # B-frames are decoded out of display order. Sending one frame per display
    # slot, early enough that none arrives after it is due, keeps a steady rate.
    slots = sorted(shown)
    delay = max(slot - time for slot, time in zip(slots, shown))
    sent = [slot - delay for slot in slots]
    count = len(frames)
    duration = slots[-1] * count / (count - 1) if count > 1 else 0.04
    return Media(codec, frames, shown, sent, duration, keyframes, sets, audio)
