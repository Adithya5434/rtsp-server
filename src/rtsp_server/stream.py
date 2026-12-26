import copy
import logging
import math
import threading
import time
from bisect import bisect_right
from pathlib import Path

from . import media
from .codecs import aac, adpcm, g711, h264, h265, mjpeg, mp3, mpegts, opus, pcm
from .codecs.h264 import split_nals
from .store import Frames, Slices, Spool, keep_in_memory, map_file

log = logging.getLogger(__name__)
FORMATS = {"h264": h264, "h265": h265, "mjpeg": mjpeg, "mpegts": mpegts}
EXTENSIONS = {".h264": "h264", ".264": "h264",
              ".h265": "h265", ".265": "h265", ".hevc": "h265",
              ".mjpeg": "mjpeg", ".mjpg": "mjpeg", ".ts": "mpegts"}
AUDIO_CODECS = ("aac", "pcma", "pcmu", "l16", "l24", "opus", "mp3", "g726", *adpcm.BITS)
# Any other audio file is read as AAC
AUDIO_EXTENSIONS = {".al": "pcma", ".alaw": "pcma", ".pcma": "pcma",
                    ".ul": "pcmu", ".ulaw": "pcmu", ".mulaw": "pcmu", ".pcmu": "pcmu",
                    ".g722": "g722", ".g726": "g726-32"}


class Stream:
    def __init__(self, path: str, codec: str | None = None, server=None,
                 audio_codec: str | None = None, multicast: bool = False,
                 audio_rate: int = 48000, audio_channels: int = 2):
        if codec == "hevc":            # H.265's other name, as FFmpeg calls it
            codec = "h265"
        if codec is not None and codec not in FORMATS:
            raise ValueError(f"unknown codec: {codec}")
        if audio_codec is not None:
            if audio_codec not in AUDIO_CODECS:
                raise ValueError(f"audio_codec must be one of {AUDIO_CODECS}")
            if codec is None:
                raise ValueError("live audio needs a video codec too")
            if codec == "mpegts":
                raise ValueError("an MPEG-TS stream carries its own sound")
        if audio_codec in pcm.WIDTHS and (audio_channels not in (1, 2) or audio_rate < 1000):
            raise ValueError("audio_channels must be 1 or 2, and audio_rate at least 1000")
        if audio_codec == "opus" and audio_channels not in (1, 2):
            raise ValueError("audio_channels must be 1 or 2")
        if audio_codec == "g726":
            audio_codec = "g726-32"    # the usual rate

        self.path = path
        self.codec = codec
        self.format = FORMATS.get(codec)   # None until a file says what it is
        self.audio_codec = audio_codec
        self.has_audio = audio_codec is not None
        self.multicast = multicast
        self.paused = False
        self._server = server
        self._viewers = set()          # sessions that are playing
        self._broadcast = None          # the shared multicast sender, while in use
        self._live = False             # set by the first send_frame()

        # Filled in by set_file()
        self.file = None
        self.loop = True
        self.fps = 25
        self.frames: list[list[bytes]] = []
        self.keyframes = []
        self._shown = self._sent = self._length = None

        # Live streaming
        self._sets = {}                # NAL type -> latest parameter set
        self._jpeg = mjpeg.Packetizer() if codec == "mjpeg" else None
        self._ts = mpegts.Live() if codec == "mpegts" else None
        self._next_audio = None        # when the next live audio frame is expected
        self._audio_lock = threading.Lock()   # send_audio() from several threads
        self._mp3 = None               # splits live MP3 into frames
        # For live AAC this stays None until the first send_audio(), which
        # brings the decoder settings. The others need none from the data.
        self.audio = None
        if audio_codec in g711.PAYLOAD_TYPES:
            self.audio = g711.parse(b"", audio_codec)
        elif audio_codec in pcm.WIDTHS:
            self.audio = pcm.parse(b"", audio_codec, audio_rate, audio_channels)
        elif audio_codec == "opus":
            self.audio = opus.parse(b"", audio_channels)
        elif audio_codec in adpcm.BITS:
            self.audio = adpcm.parse(b"", audio_codec)
        elif audio_codec == "mp3":
            self._mp3 = mp3.LiveMP3()
            self.audio = mp3.MP3Audio([], [])

    def set_file(self, file: str, audio: str | None = None, loop: bool = True,
                 fps: float = 25, in_memory: bool = False) -> None:
        """Serve a file on this stream. It is read from disk unless in_memory."""
        if self.file is not None:
            raise RuntimeError("this stream already has a file")
        if self.audio_codec is not None or self._live or self._viewers:
            raise RuntimeError("set_file() cannot be used on a live stream")
        if not (math.isfinite(fps) and fps > 0):
            raise ValueError(f"fps must be a number above 0, not {fps}")
        loaded = copy.copy(self)       # if loading fails, self is untouched
        with keep_in_memory(in_memory):
            loaded._load(file, audio, loop, fps)
        self.__dict__.update(loaded.__dict__)

    def _load(self, file: str, audio: str | None, loop: bool, fps: float) -> None:
        if not Path(file).is_file():
            raise FileNotFoundError(file)
        suffix = Path(file).suffix.lower()
        codec = self.codec
        container = None               # set for MP4, MKV and the like
        if suffix in media.EXTENSIONS:
            # An audio file of its own replaces the container's sound
            container = media.load(file, with_audio=audio is None)
            if codec not in (None, container.codec):
                raise ValueError(f"the file holds {container.codec}, not {codec}")
            codec = container.codec
        codec = codec or EXTENSIONS.get(suffix)
        if codec == "mpegts" and audio is not None:
            raise ValueError("an MPEG-TS stream carries its own sound")
        if codec not in FORMATS:
            raise ValueError(f"unknown or missing codec: {codec}")

        self.file = file
        self.codec = codec
        self.format = FORMATS[codec]
        self.loop = loop
        self.fps = fps
        self.has_audio = audio is not None
        self._sets = {}
        self._jpeg = mjpeg.Packetizer() if codec == "mjpeg" else None
        self._ts = mpegts.Live() if codec == "mpegts" else None

        if audio is not None and Path(audio).suffix.lower() == ".wav":
            try:
                self.audio = pcm.load(audio)
            except ValueError:         # G.722, G.726 and so on need PyAV
                self.audio = media.load_audio(audio)
            self.audio_codec = getattr(self.audio, "codec", "aac")
        elif audio is not None and Path(audio).suffix.lower() == ".mp3":
            self.audio = media.load_audio(audio)
            self.audio_codec = "mp3"
        elif audio is not None and Path(audio).suffix.lower() in (".opus", ".ogg"):
            self.audio = opus.load(audio)
            self.audio_codec = "opus"
        elif audio is not None:
            self.audio_codec = AUDIO_EXTENSIONS.get(Path(audio).suffix.lower(), "aac")
            if self.audio_codec == "aac":
                self.audio = aac.load(audio)
            elif self.audio_codec in adpcm.BITS:
                self.audio = adpcm.load(audio, self.audio_codec)
            else:
                self.audio = g711.load(audio, self.audio_codec)

        # For files these are kept on disk and read when they are sent
        keyframes = []
        self.frames: list[list[bytes]] = []
        # Container files say when each frame is shown; raw files do not
        self._shown = self._sent = self._length = None
        if container:
            self.frames = container.frames
            if self._jpeg:
                self.frames = self._packed(frame[0] for frame in self.frames)
            self._shown, self._sent = container.shown, container.sent
            self._length = container.duration
            self._sets.update(container.sets)
            keyframes = container.keyframes
            if self.parameter_sets is None:
                raise ValueError(f"no decoder settings found in {file}")
            if container.audio:
                self.audio, self.has_audio = container.audio, True
                self.audio_codec = getattr(container.audio, "codec", "aac")
        elif file is not None and self._ts:
            ts = mpegts.load(file)     # each "frame" is one RTP payload
            self.frames = Frames(ts.payloads)
            for _ in range(len(ts.payloads)):
                self.frames.add(1)
            self._shown = self._sent = ts.times
            self._length = ts.duration
            self._counts = ts.counts
        elif file is not None and self._jpeg:
            self.frames = self._packed(mjpeg.read_file(file))
            if not self.frames:
                raise ValueError(f"no video frames in {file}")
        elif file is not None:
            data = map_file(file)
            spans = list(h264.nal_spans(data))
            for start, size in spans:
                kind = self.format.nal_type(data[start:start + 1])
                if kind in self.format.PARAMETER_SETS and kind not in self._sets:
                    self._sets[kind] = data[start:start + size]
            if self.parameter_sets is None:
                raise ValueError(f"no decoder settings found: is this a raw {self.format.NAME} file?")
            nals = Slices(data)
            self.frames = Frames(nals)
            # A frame's NAL units are told apart by their first few bytes
            head = lambda span: data[span[0]:span[0] + min(span[1], 3)]
            keyframes = []
            for frame in self.format.split_frames(spans, head):
                if any(self.format.is_keyframe(head(span)) for span in frame):
                    keyframes.append(len(self.frames))
                for start, size in frame:
                    nals.add(start, size)
                self.frames.add(len(frame))
            if not self.frames:
                raise ValueError(f"no video frames in {file}")
        # Frame numbers where decoding can start; every MJPEG picture is one
        if file is not None and self._ts:
            keyframes = ts.keyframes
        elif self._jpeg:
            keyframes = list(range(len(self.frames)))
        self.keyframes = keyframes

    def _packed(self, pictures) -> Frames:
        """Cut MJPEG pictures into RTP payloads, kept on disk."""
        spool = Spool()
        frames = Frames(spool.pieces)
        for picture in pictures:
            payloads = self._jpeg(picture)
            for payload in payloads:
                spool.add(payload)
            frames.add(len(payloads))
        spool.close()
        return frames

    @property
    def parameter_sets(self) -> list[bytes] | None:
        """The settings a decoder needs, in order; None until all have arrived."""
        if self.format is None:
            return None
        kinds = self.format.PARAMETER_SETS
        if not all(kind in self._sets for kind in kinds):
            return None
        return [self._sets[kind] for kind in kinds]

    @property
    def ready(self) -> bool:
        """True once a viewer can be told everything about the stream."""
        return self.parameter_sets is not None and (self.audio is not None or not self.has_audio)

    @property
    def duration(self) -> float | None:
        """Length of the file in seconds; None for live streams."""
        if self.file is None:
            return None
        return self._length or len(self.frames) / self.fps

    def shown_at(self, index: int) -> float:
        """When a file's frame is displayed, in seconds from the start."""
        return index / self.fps if self._shown is None else self._shown[index]

    def frame(self, index: int, loops: int) -> list[bytes]:
        """A file's frame as sent on this pass of the file."""
        if self._ts and loops:         # a transport stream has clocks inside
            return [mpegts.restamp(payload, loops, self.duration, self._counts)
                    for payload in self.frames[index]]
        return self.frames[index]

    def sent_at(self, index: int) -> float:
        """When to send it. Earlier than shown_at() if there are B-frames."""
        return index / self.fps if self._sent is None else self._sent[index]

    def keyframe_at(self, seconds: float) -> int:
        """The last keyframe displayed at or before this time."""
        if self._shown is None:
            return self.keyframe_before(int(seconds * self.fps + 1e-6))
        times = [self._shown[i] for i in self.keyframes]
        found = bisect_right(times, seconds + 1e-6)
        return self.keyframes[found - 1] if found else 0

    def keyframe_before(self, index: int) -> int:
        """The last keyframe at or before this frame."""
        found = bisect_right(self.keyframes, index)
        return self.keyframes[found - 1] if found else 0

    @property
    def viewers(self) -> int:
        shared = self._broadcast
        if shared is None:
            return len(self._viewers)
        # The shared sender is not a viewer; the sessions listening to it are
        own = len(self._viewers - {shared.session})
        return own + len(shared.listeners)

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def remove(self) -> None:
        """Delete this stream and disconnect its viewers."""
        self._server.remove_stream(self.path)

    def send_frame(self, data: bytes, timestamp: float | None = None) -> None:
        """Send one encoded frame (in this stream's codec) to everyone watching. Safe from any thread.

        timestamp is in seconds; leave it out to use the time of the call.
        """
        if self.file is not None:
            raise RuntimeError("send_frame() is only for streams without a file")
        if self.format is None:
            raise RuntimeError("live streaming needs add_stream(path, codec=...)")
        self._live = True
        when = time.monotonic() if timestamp is None else timestamp
        self._server._call(self._deliver, bytes(data), when)

    def send_audio(self, data: bytes, timestamp: float | None = None) -> None:
        """Send audio to everyone watching. Safe from any thread.

        data is whole ADTS frames for "aac", or any number of samples for
        "pcma" and "pcmu". For "l16" and "l24" it is raw little-endian samples,
        with the channels taking turns. For "opus" it is one Opus packet.
        "g722" and "g726" take any number of encoded bytes, and "mp3" any
        piece of an MP3 byte stream.

        timestamp is when the first frame starts, on the same clock as
        send_frame(). Leave it out to follow on from the previous audio.
        """
        if self.file is not None or not self.has_audio:
            raise RuntimeError("send_audio() needs a live stream with an audio_codec")
        with self._audio_lock:
            if self.audio_codec == "aac":
                audio, used = aac.parse(bytes(data))
                if used != len(data):
                    raise ValueError("send_audio() needs whole ADTS frames")
            elif self.audio_codec in pcm.WIDTHS:
                audio = pcm.parse(bytes(data), self.audio_codec,
                                  self.audio.sample_rate, self.audio.channels)
            elif self.audio_codec == "opus":
                audio = opus.parse(bytes(data), self.audio.channels)
            elif self.audio_codec in adpcm.BITS:
                audio = adpcm.parse(bytes(data), self.audio_codec)
            elif self.audio_codec == "mp3":
                audio = self._mp3.parse(bytes(data))
            else:
                audio = g711.parse(bytes(data), self.audio_codec)
            if not audio.frames:
                return
            if timestamp is None:
                # Frames are evenly spaced. Only jump ahead to the clock after a gap,
                # so uneven calls do not make the sound stutter. Never jump back:
                # after a burst the sound simply runs on from where it was.
                now = time.monotonic() - max(0, audio.duration - audio.frame_duration)
                timestamp = self._next_audio
                if timestamp is None or now - timestamp > 0.5:
                    timestamp = now
            self._next_audio = timestamp + audio.duration
            self._server._call(self._deliver_audio, audio, timestamp)

    def _deliver_audio(self, audio, when: float) -> None:
        frames = [(audio.start(i), frame) for i, frame in enumerate(audio.frames)]
        audio.frames = []
        self.audio = audio             # remember the settings for DESCRIBE
        for session in self._viewers:
            if self.paused or session.need_keyframe:
                session.touch()        # start with the picture, not before it
                continue
            if session.queue.full():       # viewer too slow: skip ahead
                self._drop_queued(session)
                continue
            # One entry for each call, however many packets it makes
            session.queue.put_nowait(("audio", frames, when))

    def _drop_queued(self, session) -> None:
        while not session.queue.empty():
            session.queue.get_nowait()
        session.need_keyframe = True

    def _deliver(self, data: bytes, when: float) -> None:
        if self._jpeg:                 # one call is one picture
            try:
                nals = self._jpeg(data)
            except ValueError as error:
                log.warning("%s: %s", self.path, error)
                return
        elif self._ts:                 # any piece of a transport stream
            nals = self._ts(data)
        else:
            nals = split_nals(data)
        if not nals:
            return
        for nal in nals:               # remember the decoder settings for DESCRIBE
            kind = self.format.nal_type(nal)
            if kind in self.format.PARAMETER_SETS:
                self._sets[kind] = nal

        keyframe = any(self.format.is_keyframe(nal) for nal in nals)
        sets = self.parameter_sets or []
        present = {self.format.nal_type(nal) for nal in nals}
        # Settings this frame lacks, for a viewer who is just starting
        missing = [s for s in sets if self.format.nal_type(s) not in present]
        for session in self._viewers:
            if self.paused:
                session.need_keyframe = True
                session.touch()    # our silence, not the viewer's
                continue
            if session.queue.full():   # viewer too slow: skip ahead
                self._drop_queued(session)
            frame = nals
            if session.need_keyframe:
                if not keyframe:
                    session.touch()
                    continue
                session.need_keyframe = False
                frame = [*missing, *nals]
            session.queue.put_nowait(("video", frame, when))
