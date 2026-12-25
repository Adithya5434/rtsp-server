def parse_interleaved(header: str) -> tuple[int, int] | None:
    for option in header.split(","):
        parts = option.strip().split(";")
        if parts[0].upper() != "RTP/AVP/TCP":
            continue
        for part in parts[1:]:
            name, _, value = part.partition("=")
            if name == "interleaved":
                first, _, second = value.partition("-")
                try:
                    channels = int(first), int(second)
                except ValueError:
                    return None
                return channels if all(0 <= c <= 255 for c in channels) else None
        return 0, 1
    return None