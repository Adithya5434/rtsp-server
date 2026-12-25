from pathlib import Path

from .h264 import split_nals, split_frames, find_parameter_sets

CODECS = {".h264": "h264", ".264": "h264"}


class Stream:
    def __init__(self, path: str, file: str | None = None, codec: str | None = None, loop: bool = True, fps: float = 25):
        if file is not None:
            if not Path(file).is_file():
                raise FileNotFoundError(file)
            codec = codec or CODECS.get(Path(file).suffix.lower())
        if codec not in CODECS.values():
            raise ValueError(f"unknown or missing codec: {codec}")

        self.path = path
        self.file = file
        self.codec = codec
        self.loop = loop
        self.paused = False
        self.fps = fps
        self.frames: list[list[bytes]] = []
        self.nals: list[bytes] = []
        self.sps = self.pps = None
        if file is not None:
            self.nals = split_nals(Path(file).read_bytes())
            self.sps, self.pps = find_parameter_sets(self.nals)
            self.frames = split_frames(self.nals)

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False
