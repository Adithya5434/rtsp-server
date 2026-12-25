def build_sdp(name: str, codec_lines: list[str], address: str,
              duration: float | None = None) -> bytes:
    lines = [
        "v=0",                        # SDP version
        f"o=- 0 0 IN IP4 {address}",   # who created it
        f"s={name}",                  # stream name
        "c=IN IP4 0.0.0.0",           # address is agreed later, in SETUP
        "t=0 0",                      # no fixed start or end
        "a=control:*",                # URL for the whole stream
        # a length tells the player it may seek; live streams have none
        *([f"a=range:npt=0-{duration:.3f}"] if duration else []),
        "m=video 0 RTP/AVP 96",       # one video track, format number 96
        *codec_lines,                 # which codec, and its settings
        "a=control:trackID=0",        # URL of this track
    ]
    return ("\r\n".join(lines) + "\r\n").encode()
