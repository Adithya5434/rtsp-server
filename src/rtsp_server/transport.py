def _pair(value: str, low: int, high: int) -> tuple[int, int] | None:
    """Turn "0-1" into (0, 1), or None if it is not valid."""
    first, _, second = value.partition("-")
    try:
        numbers = int(first), int(second) if second else int(first) + 1
    except ValueError:
        return None
    return numbers if all(low <= n <= high for n in numbers) else None


def parse_transport(header: str, multicast: bool = False) -> tuple[str, int, int] | None:
    """Pick the first option we support: ("tcp", ch1, ch2), ("udp", port1, port2)
    or, for a multicast stream, ("multicast", 0, 0): there we choose the ports.
    """
    for option in header.split(","):
        parts = option.strip().split(";")
        protocol = parts[0].upper()
        params = {}
        for part in parts[1:]:
            name, _, value = part.partition("=")
            params[name.strip().lower()] = value

        if protocol == "RTP/AVP/TCP":
            channels = _pair(params.get("interleaved", "0-1"), 0, 255)
            if channels:
                return ("tcp", *channels)
        elif protocol in ("RTP/AVP", "RTP/AVP/UDP") and "multicast" not in params:
            ports = _pair(params.get("client_port", ""), 1, 65535)
            if ports:
                return ("udp", *ports)
        elif protocol in ("RTP/AVP", "RTP/AVP/UDP") and multicast:
            return ("multicast", 0, 0)
    return None
