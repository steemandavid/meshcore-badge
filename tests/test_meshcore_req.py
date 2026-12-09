"""Desktop CPython tests for requests to and answers from repeaters and room servers.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_req.py

The wire formats come from the MeshCore firmware (docs/payloads.md,
examples/simple_repeater/MyMesh.cpp). A mistake here does not fail loudly: the server
just never answers.
"""

import struct

import mcbadge_crypto as mc
import mcbadge_req as rq
from mcbadge_dm import decode_path, build_path_ack


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def _keys():
    me_pub, me_prv = mc.generate_keypair(seed=bytes([7] * 32))
    srv_pub, srv_prv = mc.generate_keypair(seed=bytes([9] * 32))
    return me_pub, me_prv, srv_pub, srv_prv, mc.shared_secret(me_prv, srv_pub)


def test_login_and_request_roundtrip():
    me_pub, _me_prv, srv_pub, srv_prv, secret = _keys()
    _assert(secret == mc.shared_secret(srv_prv, me_pub))
    ts = 0x662D5A10
    payload = rq.encode_login(secret, me_pub, srv_pub[0], ts, "cqdeon4bds")
    _assert(payload[0] == srv_pub[0] and payload[1:33] == me_pub and len(payload) == 33 + 2 + 16)
    # what the server sees: it derives the same secret from the pubkey in the packet
    got = rq.decode_envelope(payload[0:1] + bytes([me_pub[0]]) + payload[33:], me_pub[0] if False else srv_pub[0],
                             [(me_pub, mc.shared_secret(srv_prv, me_pub))])
    _assert(got and got[1] == struct.pack("<I", ts) + b"cqdeon4bds" + b"\x00" * 2, got)
    # a REQ and its answer
    req = rq.encode_req(secret, me_pub, srv_pub[0], ts + 5, rq.REQ_GET_STATUS)
    got = rq.decode_envelope(req, srv_pub[0], [(me_pub, secret)])
    core = struct.pack("<IB", ts + 5, rq.REQ_GET_STATUS)
    _assert(got and got[1][:len(core)] == core and set(got[1][len(core):]) <= {0}, got)
    # not for us, or from a stranger: nothing
    _assert(rq.decode_envelope(req, me_pub[0] ^ 1, [(me_pub, secret)]) is None)
    _assert(rq.decode_envelope(req, srv_pub[0], [(bytes(32), bytes(range(32)))]) is None)
    try:
        rq.encode_login(secret, me_pub, srv_pub[0], ts, "x" * 16)
        _assert(False, "a 16-byte password accepted")
    except ValueError:
        pass
    # a blank password (log in from the access list): the byte after the timestamp is 0
    blank = rq.encode_login(secret, me_pub, srv_pub[0], ts, "")
    got = rq.decode_envelope(blank[0:1] + bytes([me_pub[0]]) + blank[33:], srv_pub[0],
                             [(me_pub, mc.shared_secret(srv_prv, me_pub))])
    _assert(got and got[1][:4] == struct.pack("<I", ts) and got[1][4] == 0, got)
    print("login and request: ok")


def test_login_reply_and_stats():
    reply = struct.pack("<IBBBB", 0x662D5A20, 0, 0, 1, 0x03) + b"\x01\x02\x03\x04" + bytes([2])
    d = rq.parse_login_reply(reply)
    _assert(d == {"ok": True, "code": 0, "is_admin": True, "permissions": 3, "firmware_level": 2}, d)
    d = rq.parse_login_reply(reply[:4] + bytes([0x81]) + reply[5:])
    _assert(d["ok"] is False)
    _assert(rq.parse_login_reply(reply[:8]) is None)
    _assert(rq.permissions_text(3, True) == "admin" and rq.permissions_text(0) == "guest"
            and rq.permissions_text(1) == "read only" and rq.permissions_text(2) == "read/write"
            and rq.permissions_text(3) == "admin")
    stats = dict(batt_mv=4123, tx_queue_len=2, noise_floor=-108, last_rssi=-71, n_recv=1500,
                 n_sent=900, air_time_s=7200, up_time_s=93784, n_sent_flood=800, n_sent_direct=100,
                 n_recv_flood=1400, n_recv_direct=100, err_events=0, last_snr_x4=42,
                 n_direct_dups=3, n_flood_dups=77, rx_air_time_s=5000, n_recv_errors=12)
    body = struct.pack(rq._STATS_FMT, *[stats[f] for f in rq.STATS_FIELDS])
    _assert(len(body) == 56, "struct RepeaterStats is 56 bytes on the wire")
    got = rq.parse_stats(struct.pack("<I", 0x662D5A15) + body)
    _assert(got["ts"] == 0x662D5A15 and got["stats"] == stats, got)
    _assert(rq.parse_stats(struct.pack("<I", 1) + body[:40]) is None)
    lines = rq.format_stats(got)
    _assert(lines[0] == "Battery 4.12 V" and lines[1] == "Up 1d 02h 03m", lines)
    _assert("SNR 10.5" in lines[-1])
    owner = rq.parse_owner(struct.pack("<I", 5) + b"1.8.3\nBE-DDR-ON4BDS-ESP-01\nDavid ON4BDS\n" + bytes(5))
    _assert(owner["firmware"] == "1.8.3" and owner["name"] == "BE-DDR-ON4BDS-ESP-01"
            and owner["owner"] == "David ON4BDS", owner)
    print("login reply, stats and owner: ok")


def test_answer_inside_a_path_return():
    """A request that reached the server by flood is answered with a PATH return whose extra
    is the response (MyMesh.cpp: createPathReturn(..., PAYLOAD_TYPE_RESPONSE, ...))."""
    me_pub, _me_prv, srv_pub, srv_prv, secret = _keys()
    extra = struct.pack("<I", 0x662D5A15) + b"\x11\x22\x33"
    inner = bytes([0x02]) + bytes([0xAA, 0xBB]) + bytes([rq.PATH_EXTRA_RESPONSE]) + extra
    payload = bytes([me_pub[0], srv_pub[0]]) + __import__("mcbadge_dm").encrypt_then_mac(secret, inner)
    dec = decode_path(payload, me_pub[0], [(srv_pub, mc.shared_secret(srv_prv, me_pub))])
    _assert(dec and dec["path"] == bytes([0xAA, 0xBB]) and dec.get("extra_type") == rq.PATH_EXTRA_RESPONSE
            and dec["extra"][:len(extra)] == extra, dec)      # AES pads the rest with zeros
    # and the old use of a PATH return, the ack of a DM, still reads the same
    ack = bytes([1, 2, 3, 4, 5, 6])
    payload = build_path_ack(secret, me_pub[0], srv_pub[0], bytes([0xAA]), 1, ack)
    dec = decode_path(payload, me_pub[0], [(srv_pub, secret)])
    _assert(dec["ack_hash"] == bytes([1, 2, 3, 4]) and dec.get("extra_type") == 0x03, dec)
    print("answer inside a path return: ok")


def test_telemetry_lpp():
    # what the firmware's CayenneLPP writes: voltage 4.07 V and the MCU temperature on
    # channel 1, a sensor on channel 2 (-5.2 C, 65.5 %, 1013.2 hPa), GPS, then cipher padding
    lpp = (bytes([1, 116, 0x01, 0x97]) + bytes([1, 103, 0x00, 0xEB]) +
           bytes([2, 103]) + struct.pack(">h", -52) + bytes([2, 104, 131]) +
           bytes([2, 115]) + struct.pack(">H", 10132) +
           bytes([3, 136]) + (510234).to_bytes(3, "big") + (35178).to_bytes(3, "big") +
           (1250).to_bytes(3, "big"))
    pt = struct.pack("<I", 77) + lpp + b"\x00" * 7
    d = rq.parse_telemetry(pt)
    _assert(d["ts"] == 77 and len(d["records"]) == 6, d)
    lines = rq.format_telemetry(d)
    _assert(lines[:5] == ["Voltage: 4.07 V", "Temperature: 23.5 C", "Temperature (ch 2): -5.2 C",
                          "Humidity (ch 2): 65.5 %", "Pressure (ch 2): 1013.2 hPa"], lines)
    _assert(lines[5] == "GPS (ch 3): 51.0234, 3.5178, 12 m", lines)
    # an unknown type ends the list (its size is not known), a short record is dropped
    _assert(len(rq.parse_lpp(bytes([1, 116, 1, 151, 1, 250, 9, 9]))) == 1)
    _assert(rq.parse_lpp(bytes([1, 116, 1])) == [])
    _assert(rq.format_telemetry({"records": []}) == ["No telemetry"])
    _assert(rq.telemetry_request_data() == b"\x00" * 4)


def test_neighbours():
    data = rq.neighbours_request_data(count=11, offset=0, order=rq.ORDER_NEWEST, nonce=b"abcd")
    # the firmware reads payload[1..10] after the type: version, count, offset, order, prefix len
    _assert(data == bytes([0, 11, 0, 0, 0, 6]) + b"abcd", data)
    # the answer as the firmware builds it: total int16, count, then prefix 6, ago 4, snr 1
    entries = [(bytes.fromhex("72b5ba5f7801"), 42, 31), (bytes.fromhex("d747aabbccdd"), 4000, -18)]
    pt = struct.pack("<IhH", 55, 14, 2)
    for pre, ago, snr in entries:
        pt += pre + struct.pack("<Ib", ago, snr)
    d = rq.parse_neighbours(pt + b"\x00" * 9)
    _assert(d["ts"] == 55 and d["total"] == 14 and len(d["entries"]) == 2, d)
    _assert(d["entries"][1] == {"prefix": "d747aabbccdd", "ago_s": 4000, "snr": -4.5}, d)
    names = {"72b5ba5f7801": "BE-DDR-ON4BDS"}
    lines = rq.format_neighbours(d, names.get)
    _assert(lines == ["14 neighbours, newest 2", "BE-DDR-ON4BDS  SNR 7.8, 42s ago",
                      "d747aabb  SNR -4.5, 1h ago"], lines)
    _assert(rq.parse_neighbours(b"\x00" * 5) is None)
    _assert(rq.format_neighbours({"total": 0, "entries": []}) == ["0 neighbours"])


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
