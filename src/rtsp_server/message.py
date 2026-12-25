from __future__ import annotations

from dataclasses import dataclass, field

VERSION = "RTSP/1.0"

REASONS = {
    100: "Continue",
    200: "OK",
    201: "Created",
    250: "Low on Storage Space",
    300: "Multiple Choices",
    301: "Moved Permanently",
    302: "Moved Temporarily",
    303: "See Other",
    305: "Use Proxy",
    400: "Bad Request",
    401: "Unauthorized",
    402: "Payment Required",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    406: "Not Acceptable",
    407: "Proxy Authentication Required",
    408: "Request Timeout",
    410: "Gone",
    411: "Length Required",
    412: "Precondition Failed",
    413: "Request Entity Too Large",
    414: "Request-URI Too Long",
    415: "Unsupported Media Type",
    451: "Invalid parameter",
    452: "Illegal Conference Identifier",
    453: "Not Enough Bandwidth",
    454: "Session Not Found",
    455: "Method Not Valid In This State",
    456: "Header Field Not Valid",
    457: "Invalid Range",
    458: "Parameter Is Read-Only",
    459: "Aggregate Operation Not Allowed",
    460: "Only Aggregate Operation Allowed",
    461: "Unsupported Transport",
    462: "Destination Unreachable",
    500: "Internal Server Error",
    501: "Not Implemented",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
    505: "RTSP Version Not Supported",
    551: "Option not support",
}

class RTSPError(Exception):
    def __init__(self, status: int):
        super().__init__(f"{status} {REASONS[status]}")
        self.status = status

@dataclass
class Request:
    method: str
    uri: str
    version: str = VERSION
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    @property
    def content_length(self) -> int:
        value = self.headers.get("content-length", "0")
        if not (value.isascii() and value.isdigit()):
            raise RTSPError(400)
        return int(value)

def parse_request(data: bytes) -> Request:
    try:
        data = data.decode("utf-8")
    except UnicodeDecodeError:
        raise RTSPError(400)

    lines = data.split("\r\n")
    parts = lines[0].split()
    if len(parts) != 3:
        raise RTSPError(400)

    method, uri, version = parts
    if version != VERSION:
        raise RTSPError(505)

    headers = {}
    for line in lines[1:]:
        if not line:
            break
        name, colon, value = line.partition(":")
        if colon != ":":
            raise RTSPError(400)
        headers[name.strip().lower()] = value.strip()

    return Request(method, uri, version, headers)

@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def to_bytes(self) -> bytes:
        lines = [f"{VERSION} {self.status} {REASONS[self.status]}"]
        lines += [f"{name}: {value}" for name, value in self.headers.items()]
        if self.body:
            lines.append(f"Content-Length: {len(self.body)}")
        head = "\r\n".join(lines) + "\r\n\r\n"
        return head.encode("utf-8") + self.body