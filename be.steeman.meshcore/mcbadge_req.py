"""Requests to and answers from MeshCore server nodes: repeaters and room servers.

Pure Python, unit-testable off-badge. Wire formats from the MeshCore firmware
(docs/payloads.md and examples/simple_repeater/MyMesh.cpp):

  ANON_REQ (a first request, a login):  [dst hash 1][sender pubkey 32][MAC 2][ciphertext]
      ciphertext = AES(timestamp 4 | password, at most 15 bytes, zero padded)
  REQ (once the server knows us):        [dst hash 1][src hash 1][MAC 2][ciphertext]
      ciphertext = AES(timestamp 4 | request type 1 | request data)
  RESPONSE:                             [dst hash 1][src hash 1][MAC 2][ciphertext]

The key for all of them is the X25519 shared secret of the two nodes' identities, the same
one direct messages use (so `encrypt_then_mac` and `mac_then_decrypt` are reused). A server
answers a request that reached it by flood with a PATH-return that carries the response as
its "extra"; one that reached it by a direct route with a plain RESPONSE.

An answer always starts with 4 bytes: the sender's own timestamp echoed back for a REQ (a tag
to tell answers apart), the server's time for a login.
"""

import struct

from mcbadge_dm import encrypt_then_mac, mac_then_decrypt, CIPHER_MAC_SIZE

PAYLOAD_TYPE_RESPONSE = 0x01
PATH_EXTRA_RESPONSE = 0x01        # the "extra" tag inside a PATH return

REQ_GET_STATUS = 0x01             # also for guests
REQ_GET_TELEMETRY = 0x03
REQ_GET_NEIGHBOURS = 0x06
REQ_GET_OWNER = 0x07

RESP_LOGIN_OK = 0
MAX_PASSWORD_LEN = 15             # the firmware's limit for a login

# batt_mv, tx_queue_len, noise_floor, last_rssi, n_recv, n_sent, air_time_s, up_time_s,
# n_sent_flood, n_sent_direct, n_recv_flood, n_recv_direct, err_events, last_snr (x 4),
# n_direct_dups, n_flood_dups, rx_air_time_s, n_recv_errors      (struct RepeaterStats)
_STATS_FMT = "<HHhhIIIIIIIIHhHHII"      # struct.Struct does not exist in MicroPython
_STATS_SIZE = struct.calcsize(_STATS_FMT)       # 56 bytes
STATS_FIELDS = ("batt_mv", "tx_queue_len", "noise_floor", "last_rssi", "n_recv", "n_sent",
                "air_time_s", "up_time_s", "n_sent_flood", "n_sent_direct", "n_recv_flood",
                "n_recv_direct", "err_events", "last_snr_x4", "n_direct_dups", "n_flood_dups",
                "rx_air_time_s", "n_recv_errors")


def encode_login(secret, sender_pubkey, dst_hash, timestamp, password, sync_since=None):
    """The payload of an ANON_REQ that logs in with a password.

    A room server's login carries a second 4-byte field after the timestamp: fetch the
    messages since then (sync_since; None or 0 for everything)."""
    pw = password.encode("utf-8") if isinstance(password, str) else bytes(password)
    if len(pw) > MAX_PASSWORD_LEN or not pw:
        raise ValueError("a password of 1 to %d bytes" % MAX_PASSWORD_LEN)
    core = struct.pack("<I", timestamp & 0xFFFFFFFF)
    if sync_since is not None:
        core += struct.pack("<I", sync_since & 0xFFFFFFFF)
    return bytes([dst_hash & 0xFF]) + bytes(sender_pubkey) + encrypt_then_mac(secret, core + pw)


def encode_req(secret, sender_pubkey, dst_hash, timestamp, req_type, data=b""):
    """The payload of a REQ to a server that knows us."""
    core = struct.pack("<IB", timestamp & 0xFFFFFFFF, req_type) + bytes(data)
    return bytes([dst_hash & 0xFF, sender_pubkey[0]]) + encrypt_then_mac(secret, core)


def decode_envelope(payload, self_hash, candidates):
    """Decode a RESPONSE (or any [dst][src][MAC][ciphertext] payload) addressed to us.

    candidates: (pubkey, secret) pairs. Returns (pubkey, plaintext) or None."""
    payload = bytes(payload)
    if len(payload) < 2 + CIPHER_MAC_SIZE + 16:
        return None
    if payload[0] != (self_hash & 0xFF):
        return None
    mac = payload[2:2 + CIPHER_MAC_SIZE]
    ciphertext = payload[2 + CIPHER_MAC_SIZE:]
    for pubkey, secret in candidates:
        if pubkey[0] != payload[1]:
            continue
        plaintext = mac_then_decrypt(secret, mac, ciphertext)
        if plaintext is not None:
            return bytes(pubkey), plaintext
    return None


def _zstrip(pt, start):
    body = pt[start:]
    nul = body.find(b"\x00")
    return body if nul < 0 else body[:nul]


def parse_login_reply(pt):
    """[time 4][RESP_LOGIN_OK][reserved][is_admin][permissions][random 4][firmware level]."""
    if len(pt) < 13:
        return None
    _now, code, _res, admin, perms = struct.unpack_from("<IBBBB", pt, 0)
    return {"ok": code == RESP_LOGIN_OK, "code": code, "is_admin": bool(admin),
            "permissions": perms, "firmware_level": pt[12]}


def parse_stats(pt):
    """The answer to REQ_GET_STATUS: [echoed timestamp 4][RepeaterStats]."""
    if len(pt) < 4 + _STATS_SIZE:
        return None
    return {"ts": struct.unpack_from("<I", pt, 0)[0],
            "stats": dict(zip(STATS_FIELDS, struct.unpack_from(_STATS_FMT, pt, 4)))}


def parse_owner(pt):
    """The answer to REQ_GET_OWNER: [echoed timestamp 4]"firmware\\nnode name\\nowner"."""
    if len(pt) < 5:
        return None
    text = _zstrip(pt, 4).decode("utf-8", "replace").rstrip("\r\n ")
    parts = text.split("\n")
    return {"ts": struct.unpack_from("<I", pt, 0)[0], "firmware": parts[0],
            "name": parts[1] if len(parts) > 1 else "",
            "owner": "\n".join(parts[2:]) if len(parts) > 2 else ""}


def format_stats(d):
    """A repeater's status as lines for a small screen."""
    s = d["stats"]
    lines = []
    if s["batt_mv"]:
        lines.append("Battery %.2f V" % (s["batt_mv"] / 1000.0))
    up = s["up_time_s"]
    lines.append("Up %dd %02dh %02dm" % (up // 86400, up % 86400 // 3600, up % 3600 // 60))
    lines.append("Air time %dh, RX %dh" % (s["air_time_s"] // 3600, s["rx_air_time_s"] // 3600))
    lines.append("Sent %d (flood %d, direct %d)" % (s["n_sent"], s["n_sent_flood"], s["n_sent_direct"]))
    lines.append("Received %d (flood %d, direct %d)" % (s["n_recv"], s["n_recv_flood"], s["n_recv_direct"]))
    lines.append("Queue %d, errors %d, RX errors %d" % (s["tx_queue_len"], s["err_events"], s["n_recv_errors"]))
    lines.append("Noise floor %d dBm" % s["noise_floor"])
    lines.append("Last packet %d dBm, SNR %.1f" % (s["last_rssi"], s["last_snr_x4"] / 4.0))
    return lines


def permissions_text(perms, is_admin=False):
    """The role a server gave us."""
    if is_admin:
        return "admin"
    role = perms & 0x03          # PERM_ACL_ROLE_MASK: 1 guest, 2 read only, 3 admin
    return {0: "none", 1: "guest", 2: "read only", 3: "admin"}.get(role, "guest")
