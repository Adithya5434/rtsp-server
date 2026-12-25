"""Digest authentication (RFC 2617), as used by RTSP 1.0."""
import hashlib
import hmac
import re
import secrets

REALM = "rtsp-server"
_PARAMETER = re.compile(r'(\w+)=(?:"([^"]*)"|([^,\s]+))')


def new_nonce() -> str:
    return secrets.token_hex(16)


def challenge(nonce: str) -> str:
    """The value of the WWW-Authenticate header."""
    return f'Digest realm="{REALM}", nonce="{nonce}"'


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def check(header: str, method: str, uri: str, nonce: str,
          username: str, password: str) -> bool:
    """Is this Authorization header correct for this request?"""
    scheme, _, rest = header.partition(" ")
    if scheme.lower() != "digest":
        return False
    params = {name.lower(): quoted or plain for name, quoted, plain in _PARAMETER.findall(rest)}
    # VLC signs the stream's address even when it asks for a track inside it
    stream = re.sub(r"/trackID=\d+$", "", uri.rstrip("/"))
    signed = params.get("uri")
    if (params.get("username") != username or params.get("nonce") != nonce
            or signed not in (uri, stream, stream + "/")):
        return False

    secret = _md5(f"{username}:{REALM}:{password}")
    request = _md5(f"{method}:{signed}")
    expected = _md5(f"{secret}:{nonce}:{request}")
    # compare_digest takes the same time however much of the guess is right
    return hmac.compare_digest(expected.encode(), params.get("response", "").encode())
