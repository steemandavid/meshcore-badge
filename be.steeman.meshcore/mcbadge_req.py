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
import mcbadge_rptcfg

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
    messages since then (sync_since; None or 0 for everything).
    An empty password asks the server to look us up in its access list (setperm): the
    zero padding after the timestamp is what the firmware reads as "blank password"."""
    pw = password.encode("utf-8") if isinstance(password, str) else bytes(password or b"")
    if len(pw) > MAX_PASSWORD_LEN or b"\x00" in pw:
        raise ValueError("a password of at most %d bytes" % MAX_PASSWORD_LEN)
    core = struct.pack("<I", timestamp & 0xFFFFFFFF)
    if sync_since is not None:
        core += struct.pack("<I", sync_since & 0xFFFFFFFF)
    return bytes([dst_hash & 0xFF]) + bytes(sender_pubkey) + encrypt_then_mac(secret, core + pw)


def encode_req(secret, sender_pubkey, dst_hash, timestamp, req_type, data=b""):
    """The payload of a REQ to a server that knows us."""
    core = struct.pack("<IB", timestamp & 0xFFFFFFFF, req_type) + bytes(data)
    return bytes([dst_hash & 0xFF, sender_pubkey[0]]) + encrypt_then_mac(secret, core)


# --- CLI commands (F-RP-5) ----------------------------------------------------- #
# The read menu below; settings and actions are built by mcbadge_rptcfg, which also holds
# the gate every command passes (encode_cli).
# A CLI command is a TXT_MSG to a server that knows us as admin: [ts 4][txt type << 2][text].
# The firmware (CommonCLI::handleCommand) matches commands by their FIRST letters, so
# "rebootx" reboots. This app therefore never sends typed text: only these exact strings,
# each checked in the firmware to read and change nothing (the board hooks that run first
# only know "get/set radio.fem..." and "fan"). "clock" is safe: "clock sync" is matched
# before it. Left out on purpose: set, reboot, password, time, clock sync, region,
# advert, log, clear stats, start ota, neighbor.remove, sensor set, gps, powersaving.
# "get advert.interval" is read-only too, but BE-DDR-ON4BDS (v1.18.0) never answered it (3 of 3,
# while it stayed up): left out rather than a button that waits forever.
TXT_TYPE_CLI_DATA = 1
CLI_READ_COMMANDS = (
    ("Version", "ver"),
    ("Board", "board"),
    ("Clock", "clock"),
    ("Power", "power"),
    ("Radio", "get radio"),
    ("Name", "get name"),
    ("Repeat", "get repeat"),
    ("Owner", "get owner.info"),
    ("Flood max", "get flood.max"),
    ("Flood adv.", "get flood.advert.interval"),
    ("Neighbors", "neighbors"),
)
_CLI_ALLOWED = tuple(c for _, c in CLI_READ_COMMANDS)


def encode_cli(secret, sender_pubkey, dst_hash, timestamp, command, tag=None, own_pubkey_hex=None):
    """The payload of a CLI command. Only commands mcbadge_rptcfg builds pass (its
    check_command is the gate); anything else raises ValueError. With a tag the command goes
    out as "NN|command", and the firmware puts the same NN| in front of its reply."""
    why = mcbadge_rptcfg.check_command(command, own_pubkey_hex)
    if why:
        raise ValueError("refused %r: %s" % (command, why))
    text = command if tag is None else mcbadge_rptcfg.tag_command(tag, command)
    core = struct.pack("<IB", timestamp & 0xFFFFFFFF, TXT_TYPE_CLI_DATA << 2) + text.encode()
    return bytes([dst_hash & 0xFF, sender_pubkey[0]]) + encrypt_then_mac(secret, core)


def parse_cli_reply(pt):
    """A server's TXT_MSG: (timestamp, txt type, text) or None."""
    if len(pt) < 5:
        return None
    ts, flags = struct.unpack_from("<IB", pt, 0)
    return (ts, flags >> 2, _zstrip(pt, 5).decode("utf-8", "replace"))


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


# --- telemetry: Cayenne LPP, big-endian ([channel][type][value]...) ------------- #
# type: (name, size, divisor, signed, unit), from the firmware's LPPDataHelpers.h
LPP_TYPES = {
    0: ("Digital in", 1, 1, False, ""), 1: ("Digital out", 1, 1, False, ""),
    2: ("Analog in", 2, 100, True, ""), 3: ("Analog out", 2, 100, True, ""),
    100: ("Sensor", 4, 1, False, ""), 101: ("Light", 2, 1, False, " lx"),
    102: ("Presence", 1, 1, False, ""), 103: ("Temperature", 2, 10, True, " C"),
    104: ("Humidity", 1, 2, False, " %"), 113: ("Acceleration", 6, 1000, True, " G"),
    115: ("Pressure", 2, 10, False, " hPa"), 116: ("Voltage", 2, 100, False, " V"),
    117: ("Current", 2, 1000, True, " A"), 118: ("Frequency", 4, 1, False, " Hz"),
    120: ("Percentage", 1, 1, False, " %"), 121: ("Altitude", 2, 1, True, " m"),
    125: ("Concentration", 2, 1, False, " ppm"), 128: ("Power", 2, 1, False, " W"),
    130: ("Distance", 4, 1000, False, " m"), 131: ("Energy", 4, 1000, False, " kWh"),
    132: ("Direction", 2, 1, False, " deg"), 133: ("Unix time", 4, 1, False, ""),
    134: ("Gyro", 6, 100, True, " deg/s"), 135: ("Colour", 3, 1, False, ""),
    136: ("GPS", 9, 1, True, ""), 142: ("Switch", 1, 1, False, ""),
}
TELEM_CHANNEL_SELF = 1


def _lpp_int(b, signed):
    v = 0
    for x in b:
        v = (v << 8) | x
    if signed and b and v & (1 << (len(b) * 8 - 1)):
        v -= 1 << (len(b) * 8)
    return v


def parse_lpp(data):
    """Cayenne LPP records as (channel, type, name, value, unit). value is a float, a tuple
    for the multi-axis types and GPS (lat, lon, alt). Stops at channel 0 (the zero padding
    of the cipher), at an unknown type (its size is not known) and at a short record."""
    out = []
    i = 0
    data = bytes(data)
    while i + 2 <= len(data):
        ch, t = data[i], data[i + 1]
        if ch == 0 or t not in LPP_TYPES:
            break
        name, size, div, signed, unit = LPP_TYPES[t]
        if i + 2 + size > len(data):
            break
        raw = data[i + 2:i + 2 + size]
        if t == 136:
            value = (_lpp_int(raw[0:3], True) / 10000.0, _lpp_int(raw[3:6], True) / 10000.0,
                     _lpp_int(raw[6:9], True) / 100.0)
        elif size == 6:
            value = tuple(_lpp_int(raw[k:k + 2], True) / div for k in (0, 2, 4))
        elif t == 135:
            value = tuple(raw)
        else:
            value = _lpp_int(raw, signed) / div
        out.append((ch, t, name, value, unit))
        i += 2 + size
    return out


def parse_telemetry(pt):
    """The answer to REQ_GET_TELEMETRY: [echoed timestamp 4][Cayenne LPP]."""
    if len(pt) < 4:
        return None
    return {"ts": struct.unpack_from("<I", pt, 0)[0], "records": parse_lpp(pt[4:])}


def telemetry_request_data():
    """The 4 bytes after the type: the first is the inverse of a permission mask (0 = all
    the server allows us), the rest reserved."""
    return b"\x00\x00\x00\x00"


def format_telemetry(d):
    lines = []
    for ch, t, name, value, unit in d.get("records") or []:
        where = "" if ch == TELEM_CHANNEL_SELF else " (ch %d)" % ch
        if t == 136:
            text = "%.4f, %.4f, %.0f m" % value
        elif isinstance(value, tuple):
            text = ", ".join("%g" % v for v in value) + unit
        elif t == 116:
            text = "%.2f%s" % (value, unit)
        elif t in (0, 1, 102, 142, 100, 133):
            text = "%d%s" % (value, unit)
        else:
            text = "%.1f%s" % (value, unit)
        lines.append("%s%s: %s" % (name, where, text))
    return lines or ["No telemetry"]


# --- neighbours ------------------------------------------------------------- #
NEIGHBOURS_PREFIX_LEN = 6
NEIGHBOURS_MAX = 11           # what fits the firmware's 130-byte results buffer at 6 + 5 bytes
ORDER_NEWEST, ORDER_OLDEST, ORDER_STRONGEST, ORDER_WEAKEST = 0, 1, 2, 3


def neighbours_request_data(count=NEIGHBOURS_MAX, offset=0, order=ORDER_NEWEST,
                            prefix_len=NEIGHBOURS_PREFIX_LEN, nonce=b"\x00\x00\x00\x00"):
    """[version 0][count][offset 2, LE][order][pubkey prefix length][random 4]."""
    return struct.pack("<BBHBB", 0, count, offset, order, prefix_len) + bytes(nonce)[:4]


def parse_neighbours(pt, prefix_len=NEIGHBOURS_PREFIX_LEN):
    """The answer to REQ_GET_NEIGHBOURS: [echoed timestamp 4][total 2][count 2] then per
    neighbour [pubkey prefix][heard seconds ago 4][SNR x 4, signed 1]."""
    if len(pt) < 8:
        return None
    ts, total, count = struct.unpack_from("<IhH", pt, 0)
    entries = []
    i = 8
    size = prefix_len + 5
    for _ in range(count):
        if i + size > len(pt):
            break
        ago, snr = struct.unpack_from("<Ib", pt, i + prefix_len)
        entries.append({"prefix": bytes(pt[i:i + prefix_len]).hex(), "ago_s": ago,
                        "snr": snr / 4.0})
        i += size
    return {"ts": ts, "total": total, "entries": entries}


def ago_text(s):
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm" % (s // 60)
    if s < 86400:
        return "%dh" % (s // 3600)
    return "%dd" % (s // 86400)


def format_neighbours(d, name_of=None):
    """name_of(prefix_hex) -> a name or None."""
    lines = ["%d neighbour%s" % (d["total"], "" if d["total"] == 1 else "s")
             + ("" if len(d["entries"]) >= d["total"] else ", newest %d" % len(d["entries"]))]
    for n in d["entries"]:
        name = (name_of(n["prefix"]) if name_of else None) or n["prefix"][:8]
        lines.append("%s  SNR %.1f, %s ago" % (name, n["snr"], ago_text(n["ago_s"])))
    return lines


def permissions_text(perms, is_admin=False):
    """The role a server gave us."""
    if is_admin:
        return "admin"
    # PERM_ACL_ROLE_MASK, firmware ClientACL.h: 0 guest, 1 read only, 2 read/write, 3 admin
    # (until 0.9.8 the app read these one off: a guest showed as "none")
    role = perms & 0x03
    return {0: "guest", 1: "read only", 2: "read/write", 3: "admin"}[role]


# --- active discovery of repeaters in direct range (F-CT-7) ------------------- #
# CONTROL packets, sent zero-hop (DIRECT, empty path) and never forwarded. From the firmware
# (simple_repeater/MyMesh.cpp, sendNodeDiscoverReq and onControlDataRecv):
#   request   [0x80 | prefix_only][type filter: bit per node type][tag u32 LE][since u32 LE]
#   answer    [0x90 | node type][SNR x4 the repeater heard us with, int8][tag][public key 32]
# Only repeaters answer (companions hand it to their app), each after a random delay.
CTL_DISCOVER_REQ = 0x80
CTL_DISCOVER_RESP = 0x90
DISCOVER_WAIT_MS = 60000          # what the firmware waits for answers itself


def encode_discover_req(tag, node_types=(2,), since=0):
    filt = 0
    for t in node_types:
        filt |= 1 << t
    return struct.pack("<BBII", CTL_DISCOVER_REQ, filt, tag & 0xFFFFFFFF, since & 0xFFFFFFFF)


def parse_discover_resp(payload):
    """{"type", "snr_in" (dB, how the node heard us), "tag", "pubkey" (hex)} or None."""
    payload = bytes(payload)
    if len(payload) < 6 + 32 or (payload[0] & 0xF0) != CTL_DISCOVER_RESP:
        return None
    snr = payload[1] - 256 if payload[1] > 127 else payload[1]
    tag = struct.unpack_from("<I", payload, 2)[0]
    return {"type": payload[0] & 0x0F, "snr_in": snr / 4.0, "tag": tag,
            "pubkey": payload[6:38].hex()}
