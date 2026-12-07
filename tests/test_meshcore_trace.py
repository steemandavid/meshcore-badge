"""Desktop CPython tests for routes typed by hand and TRACE (F-CT-5, F-RP-4).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_trace.py

The repeater side is emulated as the firmware does it (Mesh::onRecvPacket): a repeater whose
hash is next appends the SNR it heard (x4, int8) to the path and sends the packet on.
"""

import struct

import mcbadge_trace as tr
from mcbadge_manager import MeshCoreManager as M
from mcbadge_packet import MeshCorePacket, ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_TRACE, encode_path_len


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_route_text():
    _assert(tr.parse_route_text("72b5, 8454") == (bytes.fromhex("72b58454"), 2))
    _assert(tr.parse_route_text("72 > 84") == (bytes.fromhex("7284"), 1))
    _assert(tr.parse_route_text(" ") == (b"", 1))
    for bad in ("72b5,84", "7", "zz", "72b5c6d7"):
        try:
            tr.parse_route_text(bad)
            raise AssertionError("accepted %r" % bad)
        except ValueError:
            pass
    _assert(tr.format_route(bytes.fromhex("72b58454"), 2) == "72b5,8454")
    print("route text: ok")


def test_round_trip_and_sizes():
    _assert(tr.round_trip(bytes.fromhex("aabbcc"), 1) == (bytes.fromhex("aabbccbbaa"), 1))
    _assert(tr.round_trip(bytes.fromhex("aa11"), 2) == (bytes.fromhex("aa11"), 2))
    # 3-byte route hashes are traced with 2-byte prefixes (TRACE sizes are 1, 2, 4, 8)
    _assert(tr.round_trip(bytes.fromhex("aa1122bb3344"), 3) == (bytes.fromhex("aa11bb33aa11"), 2))
    _assert(tr.round_trip(b"", 1) == (b"", 1))
    print("round trip: ok")


def _repeater_forward(raw, snr_db):
    """What the next repeater on the list does: append its SNR, send it on."""
    pkt = MeshCorePacket.parse(raw)
    path = pkt.path + struct.pack("b", int(snr_db * 4))
    return MeshCorePacket(pkt.header, len(path), path, pkt.payload).to_bytes()


def test_trace_contact_round_trip():
    M._instance = None
    m = M.get_instance()
    pub = "ab" * 32
    _assert(m.add_contact(pub, "friend")[0])
    _assert(m.trace_contact(pub)[0] is False, "no route yet")
    _assert(m.set_contact_path(pub, "72b5,8454") == (True, None))
    _assert(m.contact_route_text(pub) == "72b5,8454")
    _assert(m.get_contact(pub)["path_raw"] == encode_path_len(2, 2))
    m._nodes["72b5" + "00" * 30] = {"pubkey": "72b5" + "00" * 30, "name": "BE-DDR-ON4BDS"}
    m._tx_queue = []
    ok, err, tag = m.trace_contact(pub)
    _assert(ok, err)
    raw = m._tx_queue.pop()[0]
    pkt = MeshCorePacket.parse(raw)
    _assert(pkt.route_type == ROUTE_TYPE_DIRECT and pkt.payload_type == PAYLOAD_TYPE_TRACE)
    _assert(pkt.payload[9:] == bytes.fromhex("72b5845472b5") and pkt.payload[8] == 1, pkt.payload.hex())
    # out: 72b5 heard us at 9.5, 8454 heard 72b5 at -3.25, 72b5 heard 8454 at -4; back to us
    for snr in (9.5, -3.25, -4.0):
        if m.trace_result(tag) is None:
            m._ingest(raw, rssi=-70, snr=11.0)          # an unfinished copy: not a result
        raw = _repeater_forward(raw, snr)
    _assert(m.trace_result(tag) is None)
    m._ingest(raw, rssi=-62, snr=11.5)
    r = m.trace_result(tag)
    _assert(r is not None and r["snrs"] == [9.5, -3.25, -4.0] and r["final_snr"] == 11.5, r)
    _assert(r["lines"] == ["this badge > BE-DDR-ON4BDS: SNR 9.5", "BE-DDR-ON4BDS > 8454: SNR -3.2",
                           "8454 > BE-DDR-ON4BDS: SNR -4.0", "BE-DDR-ON4BDS > this badge: SNR 11.5"],
            r["lines"])
    _assert(m.set_contact_path(pub, "")[0] and not m.get_contact(pub).get("path"))
    _assert(m.set_contact_path(pub, "72b5,84")[0] is False)
    print("trace a contact's route: ok")


def test_trace_server_in_direct_range():
    M._instance = None
    m = M.get_instance()
    srv = "72b5ba5f78" + "00" * 27
    m._tx_queue = []
    ok, err, tag = m.trace_server(srv)
    _assert(ok, err)
    pkt = MeshCorePacket.parse(m._tx_queue.pop()[0])
    _assert(pkt.payload[9:] == bytes.fromhex("72b5") and pkt.payload[8] == 1)
    print("trace a server: ok")


def test_discover_repeaters():
    import mcbadge_req as rq
    from mcbadge_packet import make_header, PAYLOAD_TYPE_CONTROL
    M._instance = None
    m = M.get_instance()
    m._tx_queue = []
    _assert(m.discovered() == ([], False))
    _assert(m.discover_repeaters() == (True, None))
    pkt = MeshCorePacket.parse(m._tx_queue.pop()[0])
    _assert(pkt.route_type == ROUTE_TYPE_DIRECT and pkt.payload_type == PAYLOAD_TYPE_CONTROL)
    _assert(pkt.path_hash_count() == 0 and len(pkt.payload) == 10)
    kind, filt, tag, since = struct.unpack("<BBII", pkt.payload)
    _assert(kind == 0x80 and filt == 1 << 2 and since == 0)
    rep = "72b5" + "11" * 30
    m._nodes[rep] = {"pubkey": rep, "name": "BE-DDR-ON4BDS"}

    def answer(pub, snr_x4, tag_):
        data = struct.pack("<BbI", 0x90 | 2, snr_x4, tag_) + bytes.fromhex(pub)
        return MeshCorePacket(make_header(ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_CONTROL),
                              encode_path_len(0), b"", data).to_bytes()
    m._ingest(answer(rep, 46, tag), rssi=-58, snr=12.0)
    m._ingest(answer("aa" * 32, -20, tag), rssi=-110, snr=-6.5)
    m._ingest(answer("bb" * 32, 10, tag ^ 1), rssi=-80, snr=1.0)      # someone else's question
    found, waiting = m.discovered()
    _assert(waiting and [r["pubkey"] for r in found] == [rep, "aa" * 32], found)
    _assert(found[0]["name"] == "BE-DDR-ON4BDS" and found[0]["snr_in"] == 11.5 and found[0]["snr_out"] == 12.0)
    _assert(found[1]["snr_in"] == -5.0)
    print("discover repeaters: ok")



def test_route_fits_a_packet():
    import mcbadge_trace as tr
    _ok = lambda text: len(tr.parse_route_text(text)[0])
    if True:
        assert _ok(" ".join(["abcdef"] * 21)) == 63
        try:
            tr.parse_route_text(" ".join(["abcdef"] * 22))
            raise AssertionError("66 bytes of route accepted")
        except ValueError:
            pass
    print("route fits a packet: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
