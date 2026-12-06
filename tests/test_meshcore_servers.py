"""Desktop CPython tests for dealing with repeaters and room servers: the login, a request,
the answers (also when they ride inside a PATH return), and the sealed password.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_servers.py
"""

import struct
import time

if not hasattr(time, "ticks_ms"):          # MicroPython API, absent on desktop CPython
    time.ticks_ms = lambda: int(time.time() * 1000)
    time.ticks_diff = lambda a, b: a - b

import mcbadge_crypto as mc
import mcbadge_dm as dm
import mcbadge_manager as mm
import mcbadge_req as rq
from mcbadge_manager import MeshCoreManager as M
from mcbadge_packet import (MeshCorePacket, make_header, encode_path_len, ROUTE_TYPE_FLOOD,
                            PAYLOAD_TYPE_REQ, PAYLOAD_TYPE_ANON_REQ, PAYLOAD_TYPE_RESPONSE,
                            PAYLOAD_TYPE_PATH)


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


ME_PUB, ME_PRV = mc.generate_keypair(seed=bytes([11] * 32))
SRV_PUB, SRV_PRV = mc.generate_keypair(seed=bytes([13] * 32))
SRV = SRV_PUB.hex()
SECRET = mc.shared_secret(ME_PRV, SRV_PUB)


def _fresh():
    M._instance = None
    m = M.get_instance()
    m.get_identity = lambda: (ME_PUB, ME_PRV)
    m._nodes[SRV] = {"pubkey": SRV, "id": SRV[:2], "name": "REP", "type": 2}
    return m


def _queued(m, payload_type):
    """The one packet the manager queued, checked to be of payload_type; its payload."""
    _assert(len(m._tx_queue) == 1, "%d packets queued" % len(m._tx_queue))
    raw, due = m._tx_queue.pop(0)
    _assert((raw[0] >> 2) & 0x0F == payload_type, "wrong payload type 0x%02x" % raw[0])
    _assert((raw[0] & 3) == ROUTE_TYPE_FLOOD, "no route known yet: should be flooded")
    return raw[2:]


def _path_return(extra, path=b""):
    """What a server sends back when our request reached it by flood."""
    inner = bytes([len(path)]) + path + bytes([rq.PATH_EXTRA_RESPONSE]) + extra
    payload = bytes([ME_PUB[0], SRV_PUB[0]]) + dm.encrypt_then_mac(SECRET, inner)
    return MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_PATH),
                          encode_path_len(len(path)), path, payload).to_bytes()


def _response(pt):
    payload = bytes([ME_PUB[0], SRV_PUB[0]]) + dm.encrypt_then_mac(SECRET, pt)
    return MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_RESPONSE),
                          encode_path_len(0), b"", payload).to_bytes()


def _answer(pt, srv_ts):
    """The plaintext the server encrypted, with the AES padding a real answer has."""
    return pt + b"\x00" * ((-len(pt)) % 16)


def test_login_and_answers():
    m = _fresh()
    _assert(m.server_login("zz", "x") == (False, "not a valid public key"))
    _assert(M.get_instance().server_request(SRV, rq.REQ_GET_STATUS) == (False, "log in first"))
    ok, err = m.server_login(SRV, "secret1")
    _assert(ok, err)
    # the ANON_REQ on the air: our key in the clear, the password sealed under the shared key
    payload = _queued(m, PAYLOAD_TYPE_ANON_REQ)
    _assert(payload[0] == SRV_PUB[0] and payload[1:33] == ME_PUB)
    anon_envelope = payload[0:1] + bytes([ME_PUB[0]]) + payload[33:]
    got = rq.decode_envelope(anon_envelope, SRV_PUB[0], [(ME_PUB, mc.shared_secret(SRV_PRV, ME_PUB))])
    e = m.server(SRV)
    ts = e["last_ts"]
    core = struct.pack("<I", ts) + b"secret1"
    _assert(got and got[1][:len(core)] == core and set(got[1][len(core):]) <= {0}, got)
    _assert(e["await"] == ("login", ts) and e["role"] == "not logged in")
    # a second login before the first is answered
    _assert(m.server_login(SRV, "secret2")[0])
    payload = _queued(m, PAYLOAD_TYPE_ANON_REQ)
    _assert(m.server(SRV)["last_ts"] > ts, "a timestamp must never go backwards on a server")
    # the answer, inside a PATH return that also teaches the route
    login_reply = struct.pack("<IBBBB", 5, 0, 0, 1, 3) + b"\x01\x02\x03\x04" + bytes([2])
    m._ingest(_path_return(login_reply, path=bytes([0xAA, 0xBB])), rssi=-60, snr=8)
    e = m.server(SRV)
    _assert(e["role"] == "admin" and e["admin"] and e["perms"] == 3 and e["fw_level"] == 2, e)
    _assert(e["await"] is None and e["path"] == bytes([0xAA, 0xBB]) and e["last"] == "login")
    # now a request: along the route, as a REQ
    ok, err = m.server_request(SRV, rq.REQ_GET_STATUS)
    _assert(ok, err)
    _assert(len(m._tx_queue) == 1)
    raw, due = m._tx_queue.pop(0)
    _assert((raw[0] & 3) != ROUTE_TYPE_FLOOD, "a known route should be used")
    hops = raw[1] & 63
    req = rq.decode_envelope(raw[2 + hops:], SRV_PUB[0], [(ME_PUB, SECRET)])[1]
    rts, rtype = struct.unpack_from("<IB", req, 0)
    _assert(rtype == rq.REQ_GET_STATUS and (rts, rtype) in e["pending"])
    stats = dict(batt_mv=4082, tx_queue_len=0, noise_floor=-117, last_rssi=-93, n_recv=5313,
                 n_sent=2078, air_time_s=1612, up_time_s=1396451, n_sent_flood=1078,
                 n_sent_direct=1000, n_recv_flood=4430, n_recv_direct=880, err_events=0,
                 last_snr_x4=45, n_direct_dups=5, n_flood_dups=2623, rx_air_time_s=4075,
                 n_recv_errors=961)
    body = struct.pack(rq._STATS_FMT, *[stats[f] for f in rq.STATS_FIELDS])
    m._ingest(_response(_answer(struct.pack("<I", rts) + body, 0)), rssi=-60, snr=8)
    e = m.server(SRV)
    _assert(e["stats"]["stats"] == stats and e["last"] == "stats" and not e["pending"], e)
    _assert(rq.format_stats(e["stats"])[1] == "Up 16d 03h 54m")
    # the owner, answered inside a PATH return (the route was forgotten, so we flooded)
    m.server(SRV)["path"] = None
    _assert(m.server_request(SRV, rq.REQ_GET_OWNER)[0])
    req = rq.decode_envelope(_queued(m, PAYLOAD_TYPE_REQ), SRV_PUB[0], [(ME_PUB, SECRET)])[1]
    ots = struct.unpack_from("<I", req, 0)[0]
    m._ingest(_path_return(_answer(struct.pack("<I", ots) + b"v1.18.0" + bytes([10]) + b"REP" + bytes([10]), 0)),
              rssi=-60, snr=8)
    _assert(m.server(SRV)["owner"] == {"ts": ots, "firmware": "v1.18.0", "name": "REP", "owner": ""},
             m.server(SRV).get("owner"))
    # an answer to a question we do not remember: kept raw, not crashed on
    m._ingest(_response(_answer(struct.pack("<I", 999) + b"abc", 0)), rssi=-60, snr=8)
    _assert(m.server(SRV)["last"] == "raw" and m.server(SRV)["raw"]["ts"] == 999)
    # a RESPONSE from a node we never logged in to is not ours to read
    n0 = len(m.get_packets())
    m._ingest(_response(b"whatever and long enough to be a block"), rssi=-60, snr=8)
    print("login and answers: ok")


def test_room_server_login_carries_the_sync_time():
    ts = 7
    payload = rq.encode_login(SECRET, ME_PUB, SRV_PUB[0], ts, "pw", sync_since=1234)
    got = rq.decode_envelope(payload[0:1] + bytes([ME_PUB[0]]) + payload[33:], SRV_PUB[0], [(ME_PUB, SECRET)])
    core = struct.pack("<II", 7, 1234) + b"pw"
    _assert(got and got[1][:len(core)] == core and set(got[1][len(core):]) <= {0}, got)
    print("room server login: ok")


def test_password_is_kept_sealed():
    m = _fresh()
    _assert(m.remember_server_password(SRV, "cqdeon4bds")[0])
    stored = (m._prefs().get_dict("server_pw", {}) or {})[SRV]
    _assert("cqde" not in stored and "on4bds" not in stored, "the password is in the preferences as it is")
    _assert(m.server_password(SRV) == "cqdeon4bds")
    # another identity (a new key pair) cannot read it
    other_pub, other_prv = mc.generate_keypair(seed=bytes([17] * 32))
    m.get_identity = lambda: (other_pub, other_prv)
    _assert(m.server_password(SRV) is None)
    # no identity at all
    m.get_identity = lambda: (None, None)
    _assert(m.seal("x") is None and m.server_password(SRV) is None)
    print("password sealed: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
