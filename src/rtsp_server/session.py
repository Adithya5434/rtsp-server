import asyncio
import secrets
from dataclasses import dataclass, field 

from .stream import Stream
from .rtp import RTPSender

@dataclass
class Session:
    stream: Stream
    channels: tuple[int, int]
    writer: asyncio.StreamWriter      # where the video will go
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    state: str = "ready"
    rtp: RTPSender = field(default_factory=RTPSender)
    timestamp: int = field(default_factory=lambda: secrets.randbits(32))
    position: int = 0
    task: asyncio.Task | None = None