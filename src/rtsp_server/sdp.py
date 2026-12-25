import base64


def build_sdp(name: str, sps: bytes, pps: bytes, address: str,
              duration: float | None = None) -> bytes:
    profile = sps[1:4].hex()
    sets = ",".join(base64.b64encode(n).decode("ascii") for n in (sps, pps))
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
        "a=rtpmap:96 H264/90000",     # 96 = H.264, 90000 Hz clock
        f"a=fmtp:96 packetization-mode=1;profile-level-id={profile};"
        f"sprop-parameter-sets={sets}",
        "a=control:trackID=0",        # URL of this track
    ]
    return ("\r\n".join(lines) + "\r\n").encode()