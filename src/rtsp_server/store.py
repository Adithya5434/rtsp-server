"""Keeps a file's frames on disk, and reads each one when it is needed.

Only where each frame lies is held in memory. Frames are read with ordinary
file reads, so what has been read stays in the operating system's file cache
and is not part of this program's memory (a memory-mapped file would be).
Frames inside an MP4 or MKV file are read from that file too. Only data that
is not there as it must be sent (MJPEG packets, say) is written once to a
temporary file, which is deleted by itself.
"""
import io
import tempfile
import threading
import weakref
from array import array
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar

BLOCK = 64 * 1024                      # read this much at a time for small pieces
BLOCKS = 16                            # and keep this many of them

_in_memory = ContextVar("in_memory", default=False)


@contextmanager
def keep_in_memory(wanted: bool):
    """Files opened inside this block are held in memory, not read from disk."""
    token = _in_memory.set(wanted)
    try:
        yield
    finally:
        _in_memory.reset(token)


class FileData:
    """An open file that can be indexed, sliced and searched like bytes."""

    def __init__(self, handle):
        self._file = handle
        self._size = handle.seek(0, 2)
        self._blocks = {}              # number -> bytes, oldest first
        self._lock = threading.Lock()
        weakref.finalize(self, handle.close)

    def __len__(self) -> int:
        return self._size

    def _read(self, start: int, size: int) -> bytes:
        with self._lock:
            self._file.seek(start)
            return self._file.read(size)

    def _block(self, number: int) -> bytes:
        block = self._blocks.get(number)
        if block is None:
            block = self._read(number * BLOCK, BLOCK)
            with self._lock:
                self._blocks[number] = block
                while len(self._blocks) > BLOCKS:
                    del self._blocks[next(iter(self._blocks))]
        return block

    def __getitem__(self, index):
        if not isinstance(index, slice):
            if index < 0:
                index += self._size
            if not 0 <= index < self._size:
                raise IndexError(index)
            return self._block(index // BLOCK)[index % BLOCK]
        start, stop, step = index.indices(self._size)
        assert step == 1
        if stop <= start:
            return b""
        first = start // BLOCK
        if (stop - 1) // BLOCK == first:       # all in one block
            return self._block(first)[start - first * BLOCK:stop - first * BLOCK]
        if stop - start > BLOCK:
            return self._read(start, stop - start)
        return (self._block(first)[start - first * BLOCK:]
                + self._block(first + 1)[:stop - (first + 1) * BLOCK])

    def find(self, wanted: bytes, start: int = 0, end: int | None = None) -> int:
        """Like bytes.find(), for a start and end that are not negative."""
        end = self._size if end is None else min(end, self._size)
        length = len(wanted)
        while end - start >= length:
            # Up to the end of this block, and far enough past it that a match
            # lying across the edge is seen
            stop = min(end, (start // BLOCK + 1) * BLOCK + length - 1)
            found = self[start:stop].find(wanted)
            if found >= 0:
                return start + found
            start = stop - length + 1
        return -1


def map_file(file) -> "FileData | bytes":
    """A read-only view of a file that slices like bytes."""
    if _in_memory.get():               # the whole file, as bytes
        with open(file, "rb") as handle:
            return handle.read()
    handle = open(file, "rb")
    if not handle.seek(0, 2):
        handle.close()
        return b""
    return FileData(handle)


class Slices(Sequence):
    """A list of pieces of a file, each read when it is asked for."""

    def __init__(self, data=b"", change=None):
        self.data = data
        self.change = change           # applied to each piece as it is read
        self.extra = b""               # pieces that are not in data (see Index)
        self.offsets = array("q")     # below 0: at -offset - 1 in extra
        self.sizes = array("q")

    def add(self, offset: int, size: int) -> None:
        self.offsets.append(offset)
        self.sizes.append(size)

    def cut(self, start: int, end: int, size: int) -> "Slices":
        """Add the pieces of this size that lie between start and end."""
        for offset in range(start, end, size):
            self.add(offset, min(size, end - offset))
        return self

    @property
    def total(self) -> int:
        """Bytes in all the pieces together, without reading them."""
        return sum(self.sizes)

    def __len__(self) -> int:
        return len(self.offsets)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        start, data = self.offsets[index], self.data
        if start < 0:
            start, data = -start - 1, self.extra
        piece = data[start:start + self.sizes[index]]
        return self.change(piece) if self.change else piece

    def __eq__(self, other) -> bool:
        return isinstance(other, Sequence) and list(self) == list(other)


class Chunks(Sequence):
    """Pieces of one size in a row, such as 20 ms of sound: no index is needed."""

    def __init__(self, data, start: int, end: int, size: int, change=None):
        self.data, self.start, self.end, self.size = data, start, end, size
        self.change = change           # applied to each piece as it is read

    @property
    def total(self) -> int:
        return self.end - self.start

    def __len__(self) -> int:
        return (self.total + self.size - 1) // self.size

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        start = self.start + index * self.size
        piece = self.data[start:min(start + self.size, self.end)]
        return self.change(piece) if self.change else piece

    def __eq__(self, other) -> bool:
        return isinstance(other, Sequence) and list(self) == list(other)


def total_size(frames) -> int:
    """Bytes in all the frames, whether they are on disk or in memory."""
    return frames.total if isinstance(frames, (Slices, Chunks)) else sum(map(len, frames))


class Frames(Sequence):
    """Video frames, each a list of pieces (NAL units or RTP payloads)."""

    def __init__(self, pieces: Sequence):
        self.pieces = pieces
        self.bounds = array("q", [0])  # where each frame's pieces end

    def add(self, count: int) -> None:
        """The next count pieces make up one more frame."""
        self.bounds.append(self.bounds[-1] + count)

    def __len__(self) -> int:
        return len(self.bounds) - 1

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return [self.pieces[i] for i in range(self.bounds[index], self.bounds[index + 1])]

    def __eq__(self, other) -> bool:
        return isinstance(other, Sequence) and list(self) == list(other)


class Spool:
    """Collects data in a temporary file, to be read back piece by piece."""

    def __init__(self):
        self._in_memory = _in_memory.get()
        self._file = io.BytesIO() if self._in_memory else tempfile.TemporaryFile()
        self.size = 0
        self.pieces = Slices()

    def write(self, data: bytes) -> tuple[int, int]:
        """Append data; returns where it starts and how long it is."""
        offset = self.size
        self._file.write(data)
        self.size += len(data)
        return offset, len(data)

    def add(self, data: bytes) -> None:
        """Append data as one more piece."""
        self.pieces.add(*self.write(data))

    def close(self):
        """Finish writing. Returns the data; the pieces can now be read."""
        self._file.flush()
        data = b""
        if self._in_memory:
            data = self._file.getvalue()
            self._file.close()
        elif self.size:
            data = FileData(self._file)        # closes the file when it goes
        else:
            self._file.close()
        self.pieces.data = data
        return data


class Index(Slices):
    """Pieces of a file, plus copies of the few that are not found in it."""

    def __init__(self, data):
        super().__init__(data)
        self._spool = Spool()
        self._copies = {}              # the first few copies, to use again

    def take(self, piece: bytes, at: int) -> None:
        """Note that piece is at this place in the file, or keep a copy if at is -1."""
        if at >= 0:
            self.add(at, len(piece))
        else:
            # Decoder settings are put before every keyframe: write them once
            offset = self._copies.get(piece)
            if offset is None:
                offset = self._spool.write(piece)[0]
                if len(self._copies) < 16:
                    self._copies[piece] = offset
            self.add(-offset - 1, len(piece))

    @property
    def copied(self) -> int:
        """Bytes that had to be written to the temporary file."""
        return self._spool.size

    def close(self):
        self.extra = self._spool.close()
        return self.data
