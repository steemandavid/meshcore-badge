"""Desktop CPython tests for flood scopes (regions, transport codes).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_scope.py

The formats come from the MeshCore firmware (TransportKeyStore.cpp, RegionMap.cpp): a wrong
code does not fail loudly, the repeaters just do not pass the flood on.
"""

import hashlib
import hmac

import mcbadge_scope as sc
import mcbadge_settings as ms
from mcbadge_packet import (MeshCorePacket, make_header, encode_path_len, ROUTE_TYPE_FLOOD,
                            ROUTE_TYPE_DIRECT, ROUTE_TYPE_TRANSPORT_FLOOD, PAYLOAD_TYPE_GRP_TXT)


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_key_and_code_as_the_firmware():
    key = sc.region_key("be")
    _assert(key == hashlib.sha256(b"#be").digest()[:16])
    _assert(sc.region_key("#be") == key and sc.region_key(" be ") == key)
    _assert(sc.region_key("") is None and sc.region_key(None) is None)
    payload = bytes(range(40))
    mac = hmac.new(key, bytes([PAYLOAD_TYPE_GRP_TXT]) + payload, hashlib.sha256).digest()
    _assert(sc.transport_code(key, PAYLOAD_TYPE_GRP_TXT, payload) == int.from_bytes(mac[:2], "little"))
    print("key and code: ok")


def test_scope_a_flood_only():
    key = sc.region_key("be")
    flood = MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_GRP_TXT),
                           encode_path_len(0), b"", b"hello world 1234").to_bytes()
    scoped = sc.scope_raw(flood, key)
    pkt = MeshCorePacket.parse(scoped)
    _assert(pkt.route_type == ROUTE_TYPE_TRANSPORT_FLOOD and pkt.transport_codes[1] == 0)
    _assert(pkt.payload == b"hello world 1234" and pkt.payload_type == PAYLOAD_TYPE_GRP_TXT)
    _assert(sc.matches(pkt, key) and not sc.matches(pkt, sc.region_key("nl")))
    _assert(pkt.packet_hash() == MeshCorePacket.parse(flood).packet_hash(),
            "the scope must not change the packet hash")
    _assert(sc.scope_raw(flood, None) == flood)
    _assert(sc.scope_raw(scoped, key) == scoped, "already scoped: unchanged")
    direct = MeshCorePacket(make_header(ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_GRP_TXT),
                            encode_path_len(1), b"\xaa", b"x" * 16).to_bytes()
    _assert(sc.scope_raw(direct, key) == direct)
    print("scope a flood only: ok")


def test_setting():
    _assert(sc.clean_region("#Be-OVL ") == "Be-OVL")
    for bad in ("$secret", "two words", "x" * 31):
        try:
            sc.clean_region(bad)
            raise AssertionError("accepted %r" % bad)
        except ValueError:
            pass
    s = ms.Settings({})
    _assert(s.get("flood_scope") == "be", "region-scoped by default")
    print("setting: ok")


def test_manager_scopes_what_it_sends():
    import mcbadge_manager as mm
    from mcbadge_manager import MeshCoreManager as M
    M._instance = None
    mm.reset_desktop_prefs()
    m = M.get_instance()
    flood = MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_GRP_TXT),
                           encode_path_len(0), b"", b"0123456789abcdef").to_bytes()
    m._tx_queue = []
    m._enqueue_tx(flood)
    pkt = MeshCorePacket.parse(m._tx_queue[-1][0])
    _assert(pkt.route_type == ROUTE_TYPE_TRANSPORT_FLOOD
            and sc.matches(pkt, sc.region_key("be")), "scoped by default")
    _assert(m.set_setting("flood_scope", "#be")[0])
    _assert(m.get_setting("flood_scope") == "be")
    m._enqueue_tx(flood)
    pkt = MeshCorePacket.parse(m._tx_queue[-1][0])
    _assert(pkt.route_type == ROUTE_TYPE_TRANSPORT_FLOOD and sc.matches(pkt, sc.region_key("be")))
    _assert(not m.set_setting("flood_scope", "two words")[0])
    _assert(m.set_setting("flood_scope", "")[0])
    m._enqueue_tx(flood)
    _assert(m._tx_queue[-1][0] == flood, "explicitly unscoped")
    print("manager scopes what it sends: ok")


def test_scope_per_channel():
    import mcbadge_manager as mm
    from mcbadge_manager import MeshCoreManager as M
    M._instance = None
    mm.reset_desktop_prefs()
    m = M.get_instance()
    _assert(m.add_channel("scoped", "")[0] and m.add_channel("plain", "")[0])

    def sent(channel):
        m._tx_queue = []
        _assert(m.send_group_text(channel, "hi"))
        return MeshCorePacket.parse(m._tx_queue[-1][0])
    _assert(m.channel_scope("#scoped") == "")
    _assert(m.set_channel_scope("#scoped", "#nl") == (True, None) and m.channel_scope("#scoped") == "nl")
    _assert(m.set_channel_scope("#plain", "-") == (True, None))
    _assert(m.set_channel_scope("#plain", "two words")[0] is False)
    _assert(sc.matches(sent("#scoped"), sc.region_key("nl")), "its own region")
    _assert(sent("#plain").route_type == ROUTE_TYPE_FLOOD)
    _assert(sc.matches(sent("Public"), sc.region_key("be")), "default general scope be")
    _assert(m.set_setting("flood_scope", "nl")[0])
    _assert(sc.matches(sent("Public"), sc.region_key("nl")), "follows the general setting")
    _assert(sc.matches(sent("#scoped"), sc.region_key("nl")), "its own beats the general one")
    _assert(sent("#plain").route_type == ROUTE_TYPE_FLOOD, "- stays unscoped")
    _assert(m.set_channel_scope("#scoped", "")[0])
    _assert(sc.matches(sent("#scoped"), sc.region_key("nl")))
    _assert(m.set_setting("flood_scope", "")[0])
    _assert(sent("Public").route_type == ROUTE_TYPE_FLOOD, "clearing the general scope")
    print("scope per channel: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
