def build_sdp(name: str, video_lines: list[str], address: str,
              duration: float | None = None, audio_lines: list[str] | None = None,
              audio_type: int = 97, video_type: int = 96) -> bytes:
    address = address.partition("%")[0]        # a zone means nothing to others
    family, unspecified = ("IP6", "::") if ":" in address else ("IP4", "0.0.0.0")
    lines = [
        "v=0",                        # SDP version
        f"o=- 0 0 IN {family} {address}",   # who created it
        f"s={name}",                  # stream name
        f"c=IN {family} {unspecified}",     # address is agreed later, in SETUP
        "t=0 0",                      # no fixed start or end
        "a=control:*",                # URL for the whole stream
        # a length tells the player it may seek; live streams have none
        *([f"a=range:npt=0-{duration:.3f}"] if duration else []),
        f"m=video 0 RTP/AVP {video_type}",   # the video track and its format number
        *video_lines,                 # which codec, and its settings
        "a=control:trackID=0",        # URL of this track
    ]
    if audio_lines:
        lines += [f"m=audio 0 RTP/AVP {audio_type}", *audio_lines, "a=control:trackID=1"]
    return ("\r\n".join(lines) + "\r\n").encode()
