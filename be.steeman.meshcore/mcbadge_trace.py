"""Routes typed by hand, and TRACE: a ping along a route that reports the SNR of every hop.

Pure Python, testable on the desktop. From the MeshCore firmware (src/Mesh.cpp, createTrace
and onRecvPacket; examples/companion_radio/MyMesh.cpp, CMD_SEND_TRACE_PATH):

  payload  = [tag 4 LE][auth code 4 LE][flags 1][hashes of the repeaters to visit, in order]
  flags    = bits 0-1: log2 of the size of one hash (0 = 1 byte, 1 = 2, 2 = 4, 3 = 8)
  sent     = DIRECT with an empty path. A repeater whose hash comes next appends the SNR it
             heard the packet with (int8, x4) to the packet's path and sends it on. When every
             hash has been visited, the node that receives it has the result: the path holds
             one SNR per hop, and its own reception is the last.

Only repeaters forward a TRACE, so pinging a contact means tracing its route out to the last
repeater and back: [R1, R2, R1] for a route R1 > R2.
"""

import struct

TRACE_HASH_SIZES = (1, 2, 4, 8)
MAX_HOPS = 63
MAX_ROUTE_BYTES = 64       # MAX_PATH_SIZE: the path field of a packet


def parse_route_text(text):
    """"72b5, 8454" or "72 84" -> (path bytes, hash size). Every hash has the same size, 1 to 3
    bytes, as routes are on the air. "" -> (b"", 1). Raises ValueError."""
    tokens = (text or "").replace(",", " ").replace(">", " ").split()
    if not tokens:
        return (b"", 1)
    sizes = set()
    out = b""
    for t in tokens:
        if len(t) % 2 or not 2 <= len(t) <= 6:
            raise ValueError("each hop is 2, 4 or 6 hex digits, like 72 or 72b5")
        try:
            out += bytes.fromhex(t)
        except ValueError:
            raise ValueError("%s is not hexadecimal" % t)
        sizes.add(len(t) // 2)
    if len(sizes) > 1:
        raise ValueError("all hops must have the same length")
    if len(tokens) > MAX_HOPS:
        raise ValueError("at most %d hops" % MAX_HOPS)
    if len(out) > MAX_ROUTE_BYTES:
        # a packet's path holds 64 bytes: 64 hops of 1 byte, 32 of 2, 21 of 3
        size = len(tokens[0]) // 2
        raise ValueError("at most %d hops of %d bytes" % (MAX_ROUTE_BYTES // size, size))
    return (out, sizes.pop())


def format_route(path, hash_size):
    path = bytes(path or b"")
    n = max(1, hash_size or 1)
    return ",".join(path[i:i + n].hex() for i in range(0, len(path) - n + 1, n))


def trace_hash_size(hash_size):
    """The largest TRACE hash size that fits a route's hashes (3-byte routes trace with 2)."""
    best = 1
    for s in TRACE_HASH_SIZES:
        if s <= hash_size:
            best = s
    return best


def round_trip(path, hash_size):
    """The repeaters to visit to go out along a route and come back: R1 R2 R3 -> R1 R2 R3 R2 R1,
    with every hash cut to a TRACE hash size. Returns (hashes, trace hash size)."""
    size = trace_hash_size(hash_size)
    hops = [bytes(path[i:i + hash_size])[:size] for i in range(0, len(path) - hash_size + 1, hash_size)]
    if not hops:
        return (b"", size)
    visit = hops + hops[-2::-1]  # list
    return (b"".join(visit), size)


def encode_trace(tag, auth, hashes, size):
    flags = TRACE_HASH_SIZES.index(size)
    return struct.pack("<IIB", tag & 0xFFFFFFFF, auth & 0xFFFFFFFF, flags) + bytes(hashes)


def parse_trace(payload, path):
    """A received TRACE: {"tag", "auth", "size", "hashes": [hex...], "snrs": [dB per hop so
    far], "done"}. done = every hash visited, so this receiver holds the result. None when the
    payload is too short."""
    payload = bytes(payload)
    if len(payload) < 9:
        return None
    tag, auth, flags = struct.unpack_from("<IIB", payload, 0)
    size = 1 << (flags & 0x03)
    rest = payload[9:]
    hashes = [rest[i:i + size].hex() for i in range(0, len(rest) - size + 1, size)]
    snrs = [(b - 256 if b > 127 else b) / 4.0 for b in bytes(path or b"")]
    return {"tag": tag, "auth": auth, "size": size, "hashes": hashes, "snrs": snrs,
            "done": len(snrs) * size >= len(rest)}


def format_trace(result, name_of=None, final_snr=None):
    """Lines for a finished trace: one per hop with the SNR the next node heard it with."""
    hashes = result.get("hashes") or []
    snrs = result.get("snrs") or []
    lines = []
    prev = "this badge"
    for i, h in enumerate(hashes):
        name = (name_of(h) if name_of else None) or h
        snr = snrs[i] if i < len(snrs) else None
        lines.append("%s > %s: SNR %s" % (prev, name, "?" if snr is None else "%.1f" % snr))
        prev = name
    if final_snr is not None:
        lines.append("%s > this badge: SNR %.1f" % (prev, final_snr))
    return lines
