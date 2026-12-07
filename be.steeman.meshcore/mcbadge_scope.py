"""Flood scope: send floods inside a region, as current MeshCore companions do (F-CH-7).

Pure Python, testable on the desktop. From the MeshCore firmware (src/helpers/TransportKeyStore.cpp,
src/helpers/RegionMap.cpp, examples/companion_radio/MyMesh.cpp):

  region key      = SHA256("#" + region name)[0:16]       (a public "hashtag" region)
  transport code  = HMAC-SHA256(region key, payload type | payload)[0:2], little-endian,
                    with 0000 and FFFF reserved (moved to 0001 and FFFE)
  on the air      = route type TRANSPORT_FLOOD, transport codes (code, 0)

A repeater forwards a scoped flood when the code matches a region it allows. An unscoped
flood is forwarded only if the repeater allows the wildcard region; a repeater configured
with "deny flood" for the wildcard drops it after handling it itself. The code covers only
the payload, so the packet hash (and our de-duplication) is the same with or without it.
"""

import hashlib

from mcbadge_channel import hmac_sha256
from mcbadge_packet import (MeshCorePacket, ROUTE_TYPE_FLOOD, ROUTE_TYPE_TRANSPORT_FLOOD,
                            PH_ROUTE_MASK)

MAX_REGION_LEN = 30


def clean_region(name):
    """A region name as the user typed it, without the '#', lowercase not forced (the
    firmware hashes the exact text). "" = no scope. Raises ValueError for one it cannot use."""
    text = (name or "").strip()
    if text.startswith("#"):
        text = text[1:].strip()
    if not text:
        return ""
    if text.startswith("$"):
        raise ValueError("private regions ($...) need a key: not supported")
    if len(text) > MAX_REGION_LEN or " " in text:
        raise ValueError("a region name without spaces, at most %d characters" % MAX_REGION_LEN)
    return text


def region_key(name):
    """The 16-byte transport key of a public region, or None for no scope."""
    text = clean_region(name)
    if not text:
        return None
    return hashlib.sha256(("#" + text).encode("utf-8")).digest()[:16]


def transport_code(key, payload_type, payload):
    mac = hmac_sha256(key, bytes([payload_type & 0x0F]) + bytes(payload))
    code = mac[0] | (mac[1] << 8)
    if code == 0:
        code = 1
    elif code == 0xFFFF:
        code = 0xFFFE
    return code


def scope_raw(raw, key):
    """A packet ready to send, scoped to the region of key when it is a plain flood. Direct
    packets, packets already scoped, and any packet when key is None go out unchanged."""
    if key is None or not raw or (raw[0] & PH_ROUTE_MASK) != ROUTE_TYPE_FLOOD:
        return raw
    try:
        pkt = MeshCorePacket.parse(raw)
    except ValueError:
        return raw
    pkt.header = (pkt.header & ~PH_ROUTE_MASK & 0xFF) | ROUTE_TYPE_TRANSPORT_FLOOD
    pkt.transport_codes = (transport_code(key, pkt.payload_type, pkt.payload), 0)
    return pkt.to_bytes()


def matches(pkt, key):
    """True when a received packet is scoped to the region of key."""
    return (key is not None and pkt.has_transport_codes()
            and pkt.transport_codes[0] == transport_code(key, pkt.payload_type, pkt.payload))
