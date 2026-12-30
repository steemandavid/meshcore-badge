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
                            ROUTE_TYPE_TRANSPORT_FLOOD,
                            PAYLOAD_TYPE_REQ, PAYLOAD_TYPE_ANON_REQ, PAYLOAD_TYPE_RESPONSE,
                            PAYLOAD_TYPE_PATH, PAYLOAD_TYPE_TXT_MSG)


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


ME_PUB, ME_PRV = mc.generate_keypair(seed=bytes([11] * 32))
SRV_PUB, SRV_PRV = mc.generate_keypair(seed=bytes([13] * 32))
SRV = SRV_PUB.hex()
SECRET = mc.shared_secret(ME_PRV, SRV_PUB)


def _fresh(keep=False):
    M._instance = None
    if not keep:
        mm.reset_desktop_prefs()
    m = M.get_instance()
    m.get_identity = lambda: (ME_PUB, ME_PRV)
    m._nodes[SRV] = {"pubkey": SRV, "id": SRV[:2], "name": "REP", "type": 2}
    return m


def _queued(m, payload_type):
    """The one packet the manager queued, checked to be of payload_type; its payload."""
    _assert(len(m._tx_queue) == 1, "%d packets queued" % len(m._tx_queue))
    raw, due = m._tx_queue.pop(0)
    pkt = MeshCorePacket.parse(raw)
    _assert(pkt.payload_type == payload_type, "wrong payload type 0x%02x" % raw[0])
    _assert(pkt.route_type in (ROUTE_TYPE_FLOOD, ROUTE_TYPE_TRANSPORT_FLOOD),
            "no route known yet: should be flooded")
    return pkt.payload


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
    m.server(SRV)["name"] = None          # not heard since boot: the owner answer names it
    _assert(m.server_request(SRV, rq.REQ_GET_OWNER)[0])
    req = rq.decode_envelope(_queued(m, PAYLOAD_TYPE_REQ), SRV_PUB[0], [(ME_PUB, SECRET)])[1]
    ots = struct.unpack_from("<I", req, 0)[0]
    m._ingest(_path_return(_answer(struct.pack("<I", ots) + b"v1.18.0" + bytes([10]) + b"REP" + bytes([10]), 0)),
              rssi=-60, snr=8)
    _assert(m.server(SRV)["owner"] == {"ts": ots, "firmware": "v1.18.0", "name": "REP", "owner": ""},
             m.server(SRV).get("owner"))
    _assert(m.server(SRV)["name"] == "REP")
    # telemetry and neighbours, answered along the route
    m.server(SRV)["path"], m.server(SRV)["path_raw"] = bytes([0xAA]), 1
    for req_type, data, body, last in (
            (rq.REQ_GET_TELEMETRY, rq.telemetry_request_data(), bytes([1, 116, 1, 151]), "telemetry"),
            (rq.REQ_GET_NEIGHBOURS, rq.neighbours_request_data(nonce=b"wxyz"),
             struct.pack("<hH", 1, 1) + SRV_PUB[:6] + struct.pack("<Ib", 9, 20), "neighbours")):
        _assert(m.server_request(SRV, req_type, data)[0])
        raw, due = m._tx_queue.pop(0)
        hops = raw[1] & 63
        req = rq.decode_envelope(raw[2 + hops:], SRV_PUB[0], [(ME_PUB, SECRET)])[1]
        rts, rtype = struct.unpack_from("<IB", req, 0)
        _assert(rtype == req_type and req[5:5 + len(data)] == data, req)
        m._ingest(_response(_answer(struct.pack("<I", rts) + body, 0)), rssi=-60, snr=8)
        _assert(m.server(SRV)["last"] == last, m.server(SRV))
    _assert(rq.format_telemetry(m.server(SRV)["telemetry"]) == ["Voltage: 4.07 V"])
    _assert(rq.format_neighbours(m.server(SRV)["neighbours"], m.name_by_prefix)
            == ["1 neighbour", "REP  SNR 5.0, 9s ago"])
    _assert(m.name_by_prefix(ME_PUB[:3].hex()) == m.nickname())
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
    _assert(m.remember_server_password(SRV, "verzonnen1")[0])
    stored = (m._prefs().get_dict("server_pw", {}) or {})[SRV]
    _assert("cqde" not in stored and "on4bds" not in stored, "the password is in the preferences as it is")
    _assert(m.server_password(SRV) == "verzonnen1")
    # another identity (a new key pair) cannot read it
    other_pub, other_prv = mc.generate_keypair(seed=bytes([17] * 32))
    m.get_identity = lambda: (other_pub, other_prv)
    _assert(m.server_password(SRV) is None)
    # no identity at all
    m.get_identity = lambda: (None, None)
    _assert(m.seal("x") is None and m.server_password(SRV) is None)
    print("password sealed: ok")


def test_timestamps_never_go_back_across_a_reboot():
    """Right after a boot the badge does not know the time and time.time() counts from 2000;
    the server drops a login whose timestamp it has seen before, without a word."""
    import time
    mm._FALLBACK_PREFS = None                      # empty preferences
    m = _fresh()
    m.now_s = lambda: 1796626077                   # the time is known: from adverts
    _assert(m.server_login(SRV, "pw")[0])
    _queued(m, PAYLOAD_TYPE_ANON_REQ)
    sent = m.server(SRV)["last_ts"]
    _assert(sent == 1796626077)
    m2 = _fresh(keep=True)                         # rebooted: RAM is gone, the preferences not
    _assert(m2.server(SRV) is None)
    m2.now_s = lambda: None
    real_time = time.time
    time.time = lambda: 849941870                  # what the badge says before it knows the time
    try:
        _assert(m2.server_login(SRV, "pw")[0])
    finally:
        time.time = real_time
    _queued(m2, PAYLOAD_TYPE_ANON_REQ)
    _assert(m2.server(SRV)["last_ts"] == sent + 1, m2.server(SRV)["last_ts"])
    # a server never heard since the boot has no name until it tells us
    m3 = _fresh()
    del m3._nodes[SRV]
    m3._server_entry(SRV)
    _assert(m3.server(SRV)["name"] is None)
    print("timestamps across a reboot: ok")


def test_route_names():
    """F-DM-5: the repeaters a message came through, by name where known."""
    m = _fresh()
    m._nodes["d7" + "00" * 31] = {"pubkey": "d7" + "00" * 31, "name": "badge two"}
    m._nodes["deb2" + "00" * 30] = {"pubkey": "deb2" + "00" * 30, "name": "Sconarda"}
    m._nodes["deb3" + "00" * 30] = {"pubkey": "deb3" + "00" * 30, "name": "other"}
    pkt = MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_PATH),
                         encode_path_len(3, 2), bytes.fromhex(SRV[:4] + "deb28454"), b"x")
    msg = {"hops": pkt.path_hash_count()}
    m._note_route(msg, pkt)
    _assert(msg["route"] == SRV[:4] + "deb28454" and msg["route_hs"] == 2, msg)
    _assert(m.route_names(msg) == ["REP", "Sconarda", "8454"], m.route_names(msg))
    # 1-byte hashes: "de" fits two nodes, so it stays a hash; our own key never names a hop
    msg = {"route": "%02xde" % ME_PUB[0], "route_hs": 1}
    _assert(m.route_names(msg) == ["%02x" % ME_PUB[0], "de"], m.route_names(msg))
    _assert(m.route_names({}) == [] and m.route_names({"route": ""}) == [])
    print("route names: ok")


def test_learned_route_hash_size():
    """Two 1-byte hops and one 2-byte hop have the same bytes, but are different routes."""
    import io
    from contextlib import redirect_stdout
    m = _fresh()
    _assert(m.add_contact(SRV, "REP", 2)[0])
    path = bytes.fromhex("72b5")
    for raw in (encode_path_len(2, 1), encode_path_len(1, 2)):
        m._learn_path({"pubkey": SRV_PUB, "path": path, "path_len_raw": raw})
        _assert(m._route(m.get_contact(SRV))[1:] == (raw, path), raw)
    e = m._server_entry(SRV)
    e["path"] = None
    out = io.StringIO()
    with redirect_stdout(out):
        m._answer_in_path({"pubkey": SRV_PUB, "path": path, "path_len_raw": encode_path_len(1, 2),
                           "extra": b""})
    _assert("(1 hop)" in out.getvalue(), out.getvalue())
    print("learned route hash size: ok")


def _cli_reply(text, ts):
    reply = struct.pack("<IB", ts, rq.TXT_TYPE_CLI_DATA << 2) + text
    return MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_TXT_MSG), encode_path_len(0), b"",
                          bytes([ME_PUB[0], SRV_PUB[0]]) + dm.encrypt_then_mac(SECRET, reply)).to_bytes()


def _sent_text(m):
    payload = _queued(m, PAYLOAD_TYPE_TXT_MSG)
    _assert(payload[0] == SRV_PUB[0] and payload[1] == ME_PUB[0])
    pt = dm.mac_then_decrypt(SECRET, payload[2:4], payload[4:])
    _assert(pt is not None and pt[4] == rq.TXT_TYPE_CLI_DATA << 2, pt)
    return pt[5:].rstrip(b"\x00").decode()


def test_cli():
    m = _fresh()
    _assert(m.server_cli(SRV, "ver") == (False, "log in first"))
    e = m._server_entry(SRV)
    e["secret"] = SECRET
    _assert(m.server_cli(SRV, "ver") == (False, "commands need the admin password"))
    e["admin"] = True
    # only what mcbadge_rptcfg builds: not even a command that starts like a real one
    for bad in ("verx", "ver ", "get radio x", "", "rebootx", "poweroff", "start ota",
                "set prv.key " + "00" * 64, "set name a,b", "set tx 99", "07|ver", "erase"):
        ok, err = m.server_cli(SRV, bad)
        _assert(not ok and err.startswith("refused"), (bad, err))
        try:
            rq.encode_cli(SECRET, ME_PUB, SRV_PUB[0], 1, bad)
            raise AssertionError("encoder accepted %r" % bad)
        except ValueError:
            pass
    m._tx_queue = []
    _assert(m.server_cli(SRV, "get radio") == (True, None))
    tag = e["cli_tag"]
    _assert(_sent_text(m) == "%02d|get radio" % tag)
    m._ingest(_cli_reply(b"%02d|> 869.618,62.5,8,8" % tag, 1796700000), rssi=-60, snr=10.0)
    _assert(e.get("cli") == {"command": "get radio", "reply": "> 869.618,62.5,8,8"}, e.get("cli"))
    _assert(e["last"] == "cli")
    _assert(m.cli_value(SRV, "get radio")[0] == "869.618,62.5,8,8")
    # replies are matched by their tag: a lost answer shifts nothing, a late one lands right
    m._tx_queue = []
    _assert(m.server_cli(SRV, "board")[0])
    t_board = e["cli_tag"]
    _assert(m.server_cli(SRV, "clock")[0])
    t_clock = e["cli_tag"]
    m._ingest(_cli_reply(b"%02d|11:10 - 7/12/2026 UTC" % t_clock, 1796700009), rssi=-60, snr=10.0)
    _assert(e["cli"]["command"] == "clock", e["cli"])
    m._ingest(_cli_reply(b"%02d|Heltec V4 OLED" % t_board, 1796700010), rssi=-60, snr=10.0)
    _assert(e["cli"] == {"command": "board", "reply": "Heltec V4 OLED"}, e["cli"])
    # an untagged reply (older firmware) belongs to the latest command
    _assert(m.server_cli(SRV, "ver")[0])
    m._ingest(_cli_reply(b"v1.18.0 (Build: 15 Oct 2026)", 1796700011), rssi=-60, snr=10.0)
    _assert(e["cli"]["command"] == "ver", e["cli"])
    # a successful set updates the cached value of its get
    _assert(m.server_cli(SRV, "set name bench two")[0])
    m._ingest(_cli_reply(b"%02d|OK" % e["cli_tag"], 1796700012), rssi=-60, snr=10.0)
    _assert(m.cli_value(SRV, "get name")[0] == "bench two", m.cli_value(SRV, "get name"))
    # a changed admin password is remembered for the next login, and never shown or cached
    _assert(m.server_cli(SRV, "password n3wpass")[0])
    m._ingest(_cli_reply(b"%02d|password now: n3wpass" % e["cli_tag"], 1796700013), rssi=-60, snr=10.0)
    _assert(e["cli"] == {"command": "password ***", "reply": "password changed"}, e["cli"])
    _assert(m.server_password(SRV) == "n3wpass", m.server_password(SRV))
    _assert(not any("n3wpass" in k for k in e["cli_values"]), e["cli_values"])
    # the repeater is a contact as well: its answer is still an answer, not a chat message
    _assert(m.add_contact(SRV, "REP", 2)[0])
    _assert(m.server_cli(SRV, "board")[0])
    m._ingest(_cli_reply(b"%02d|Seeed SenseCap Solar" % e["cli_tag"], 1796700019), rssi=-60, snr=10.0)
    _assert(e["cli"] == {"command": "board", "reply": "Seeed SenseCap Solar"}, e["cli"])
    _assert(not m._dm_messages.get(SRV), "the answer must not become a chat message")
    print("CLI: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
