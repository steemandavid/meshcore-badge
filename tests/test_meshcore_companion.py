"""Desktop CPython tests for the companion protocol (F-CP-1): the frames the MeshCore phone app
sends, and what the badge answers, in the firmware's layouts.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_companion.py
"""

import struct

import mcbadge_companion as cp
import mcbadge_crypto as mc
from mcbadge_manager import MeshCoreManager as M


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


ME_PUB, ME_PRV = mc.generate_keypair(seed=bytes([11] * 32))
ALICE = mc.generate_keypair(seed=bytes([12] * 32))[0].hex()


def _setup():
    M._instance = None
    m = M.get_instance()
    m.get_identity = lambda: (ME_PUB, ME_PRV)
    m._tx_queue = []
    c = cp.Companion(m, pin=123456)
    c.set_connected(True)
    return m, c


def _ask(c, frame):
    c.feed(frame)
    c.poll()
    out = []
    while True:
        f = c.take_out()
        if f is None:
            return out
        out.append(f)


def test_handshake():
    m, c = _setup()
    out = _ask(c, bytes([cp.CMD_DEVICE_QUERY, 3]))
    _assert(len(out) == 1 and out[0][0] == cp.RESP_DEVICE_INFO, out)
    f = out[0]
    _assert(f[1] == cp.FIRMWARE_VER_CODE and struct.unpack_from("<I", f, 4)[0] == 123456)
    _assert(f[8:20].rstrip(b"\x00") == b"7 Dec 2026" and f[20:60].startswith(b"Fri3d"))
    _assert(len(f) == 82, len(f))
    out = _ask(c, bytes([cp.CMD_APP_START]) + b"\x00" * 7 + b"test-app")
    f = out[0]
    _assert(f[0] == cp.RESP_SELF_INFO and c.app_name == "test-app")
    _assert(f[4:36] == ME_PUB, "own public key")
    freq, bw, sf, cr = struct.unpack_from("<IIBB", f, 48)
    r = m.radio()
    _assert(freq == int(round(r["freq"] * 1000)) and sf == r["sf"] and cr == r["cr"], (freq, bw, sf, cr))
    _assert(f[58:].decode() == m.nickname())
    print("handshake: ok")


def test_contacts():
    m, c = _setup()
    a, b = "ab" * 32, "cd" * 32
    _assert(m.add_contact(a, "alice")[0] and m.add_contact(b, "bob")[0])
    m.set_contact_path(a, "72,84")
    out = _ask(c, bytes([cp.CMD_GET_CONTACTS]))
    _assert(out[0][0] == cp.RESP_CONTACTS_START and struct.unpack_from("<I", out[0], 1)[0] == 2)
    _assert([f[0] for f in out] == [2, 3, 3, 4], [f[0] for f in out])
    frames = {f[1:33].hex(): f for f in out[1:3]}
    fa = frames[a]
    _assert(len(fa) == 148 and fa[33] == 1 and fa[35] == 2 and fa[36:38] == bytes.fromhex("7284"))
    _assert(fa[100:132].rstrip(b"\x00") == b"alice")
    _assert(frames[b][35] == 0xFF, "no route known")
    newest = struct.unpack_from("<I", out[3], 1)[0]
    # nothing changed since: only start and end
    out = _ask(c, struct.pack("<BI", cp.CMD_GET_CONTACTS, newest))
    _assert([f[0] for f in out] == [2, 4], out)
    # remove, and an unknown key
    _assert(_ask(c, bytes([cp.CMD_REMOVE_CONTACT]) + bytes.fromhex(b)) == [bytes([0])])
    _assert(_ask(c, bytes([cp.CMD_GET_CONTACT_BY_KEY]) + bytes.fromhex(b))[0] == bytes([1, 2]))
    # the app adds one with a route
    e = "ef" * 32
    frame = (bytes([cp.CMD_ADD_UPDATE_CONTACT]) + bytes.fromhex(e) + bytes([1, 0, 1]) +
             cp._pad(b"\x72", 64) + cp._pad(b"eve", 32) + struct.pack("<I", 0))
    _assert(_ask(c, frame) == [bytes([0])])
    _assert(m.get_contact(e)["name"] == "eve" and m.contact_route_text(e) == "72")
    # a route the firmware cannot carry: hash size 4 (reserved), or more than 64 bytes
    bad = bytearray(frame)
    bad[35] = (3 << 6) | 1
    _assert(_ask(c, bytes(bad)) == [bytes([1, cp.ERR_ILLEGAL_ARG])])
    bad[35] = (2 << 6) | 22
    _assert(_ask(c, bytes(bad)) == [bytes([1, cp.ERR_ILLEGAL_ARG])])
    print("contacts: ok")


def test_messages():
    m, c = _setup()
    a = ALICE
    _assert(m.add_contact(a, "alice")[0])
    # a DM from the app
    frame = struct.pack("<BBBI", cp.CMD_SEND_TXT_MSG, 0, 0, 1700000000) + bytes.fromhex(a)[:6] + b"hello"
    out = _ask(c, frame)
    _assert(out and out[0][0] == cp.RESP_SENT and out[0][1] == 1, out)
    ack = out[0][2:6]
    msg = m.get_dm_messages(a)[-1]
    _assert(msg["text"] == "hello" and ack == bytes.fromhex(msg["ack"]))
    _assert(m._tx_queue, "on its way")
    _assert(m._mark_delivered(ack))
    pushes = []
    while True:
        f = c.take_out()
        if f is None:
            break
        pushes.append(f)
    _assert(pushes and pushes[0][0] == cp.PUSH_SEND_CONFIRMED and pushes[0][1:5] == ack, pushes)
    # unknown recipient, and a repeater command (not allowed)
    _assert(_ask(c, frame[:7] + b"\x00" * 6 + b"x") == [bytes([1, 2])])
    _assert(_ask(c, frame[:1] + b"\x01" + frame[2:]) == [bytes([1, 1])])
    # a channel message from the app, slot 0 is Public
    out = _ask(c, struct.pack("<BBBI", cp.CMD_SEND_CHANNEL_TXT_MSG, 0, 0, 1700000000) + b"hi all")
    _assert(out == [bytes([0])], out)
    _assert(m.get_messages(m.get_channels()[0].name)[-1]["text"] == "hi all")
    _assert(_ask(c, struct.pack("<BBBI", cp.CMD_SEND_CHANNEL_TXT_MSG, 0, 7, 0) + b"x") == [bytes([1, 2])])
    print("sending: ok")


def test_receive_queue():
    m, c = _setup()
    _ask(c, bytes([cp.CMD_DEVICE_QUERY, 3]))
    a = "ab" * 32
    m.add_contact(a, "alice")
    ch = m.get_channels()[0].name
    m._notify("message", (ch, {"ts": 1700000001, "sender": "bob", "text": "hey", "snr": 5.25,
                               "hops": 2, "incoming": True}))
    m._notify("message", (ch, {"ts": 1700000002, "sender": "me", "text": "mine", "incoming": False}))
    m._notify("dm", (a, {"ts": 1700000003, "sender": "alice", "text": "psst", "snr": -2.0,
                         "hops": None, "incoming": True}))
    pushes = [c.take_out(), c.take_out(), c.take_out()]
    _assert(pushes[:2] == [bytes([cp.PUSH_MSG_WAITING])] * 2 and pushes[2] is None, pushes)
    f = _ask(c, bytes([cp.CMD_SYNC_NEXT_MESSAGE]))[0]
    _assert(f[0] == cp.RESP_CHANNEL_MSG_RECV_V3 and f[1] == 21 and f[4] == 0 and f[5] == 2, f)
    _assert(struct.unpack_from("<I", f, 7)[0] == 1700000001 and f[11:] == b"bob: hey", f)
    f = _ask(c, bytes([cp.CMD_SYNC_NEXT_MESSAGE]))[0]
    _assert(f[0] == cp.RESP_CONTACT_MSG_RECV_V3 and f[1] == 0xF8 and f[4:10] == bytes.fromhex(a)[:6], f)
    _assert(f[10] == 0xFF and f[11] == 0 and f[16:] == b"psst", f)
    _assert(_ask(c, bytes([cp.CMD_SYNC_NEXT_MESSAGE])) == [bytes([cp.RESP_NO_MORE_MESSAGES])])
    # while no app is connected, messages wait without pushes
    c.set_connected(False)
    for i in range(cp.OFFLINE_QUEUE + 5):
        m._notify("message", (ch, {"ts": i, "sender": "x", "text": str(i), "incoming": True}))
    _assert(c.take_out() is None and len(c._queue) == cp.OFFLINE_QUEUE)
    print("receive queue: ok")


def test_channels_and_settings():
    m, c = _setup()
    out = _ask(c, bytes([cp.CMD_GET_CHANNEL, 0]))[0]
    pub = m.get_channels()[0]
    _assert(out[:2] == bytes([cp.RESP_CHANNEL_INFO, 0]) and out[2:34].rstrip(b"\x00") == pub.name.encode())
    _assert(out[34:50] == pub.secret[:16] and len(out) == 50)
    empty = _ask(c, bytes([cp.CMD_GET_CHANNEL, 5]))[0]
    _assert(empty[2:] == b"\x00" * 48)
    _assert(_ask(c, bytes([cp.CMD_GET_CHANNEL, 8])) == [bytes([1, 2])])
    secret = bytes(range(16))
    n = len(m.get_channels())
    _assert(_ask(c, bytes([cp.CMD_SET_CHANNEL, n]) + cp._pad(b"club", 32) + secret) == [bytes([0])])
    _assert(m.get_channel("club") is not None and bytes(m.get_channel("club").secret[:16]) == secret)
    _assert(_ask(c, bytes([cp.CMD_SET_CHANNEL, n]) + b"\x00" * 48) == [bytes([0])])
    _assert(m.get_channel("club") is None, "cleared slot removes the channel")
    # position, name, power, time
    _assert(_ask(c, struct.pack("<Bii", cp.CMD_SET_ADVERT_LATLON, 51023400, 3517800)) == [bytes([0])])
    _assert(m.position() == (51.0234, 3.5178), m.position())
    names = []
    m.set_nickname = lambda n: names.append(n) or True      # no preferences store here
    _assert(_ask(c, b"\x08badge_test") == [bytes([0])] and names == ["badge_test"])
    _assert(_ask(c, bytes([cp.CMD_SET_RADIO_TX_POWER, 30])) == [bytes([1, 6])])
    t = _ask(c, bytes([cp.CMD_GET_DEVICE_TIME]))[0]
    _assert(t[0] == cp.RESP_CURR_TIME and len(t) == 5)
    # what the badge refuses
    for cmd in (cp.CMD_EXPORT_PRIVATE_KEY, cp.CMD_FACTORY_RESET, cp.CMD_REBOOT):
        _assert(_ask(c, bytes([cmd]) + b"reset") == [bytes([cp.RESP_DISABLED])])
    _assert(_ask(c, bytes([99])) == [bytes([1, 1])])
    print("channels and settings: ok")


def test_adverts():
    m, c = _setup()
    a = "ab" * 32
    m.add_contact(a, "alice")
    c.take_out()
    m._notify("node", {"pubkey": a, "name": "alice", "type": 1})
    _assert(c.take_out() == bytes([cp.PUSH_ADVERT]) + bytes.fromhex(a))
    n = "12" * 32
    m._notify("node", {"pubkey": n, "name": "stranger", "type": 2, "lat": 51.0, "lon": 4.0})
    f = c.take_out()
    _assert(f[0] == cp.PUSH_NEW_ADVERT and f[1:33] == bytes.fromhex(n) and f[33] == 2 and len(f) == 148)
    _assert(struct.unpack_from("<ii", f, 136) == (51000000, 4000000))
    print("adverts: ok")



def test_names_end_on_a_character():
    import mcbadge_companion as mc
    field = mc._name32("é" * 20)            # 40 bytes in UTF-8
    _assert(len(field) == 32 and field[-1] == 0, field)
    field[:field.index(0)].decode("utf-8")  # no cut character
    print("names end on a character: ok")



def test_radio_params():
    import mcbadge_manager as mm
    mm.reset_desktop_prefs()
    m, c = _setup()
    def frame(khz, hz, sf, cr, *rest):
        return struct.pack("<BIIBB", cp.CMD_SET_RADIO_PARAMS, khz, hz, sf, cr) + bytes(rest)
    _assert(m.get_setting("preset") == "EU/UK (Narrow)")
    # the app's "EU/UK (Narrow)": what is in use already, nothing changes
    _assert(_ask(c, frame(869618, 62500, 8, 8)) == [bytes([0])])
    _assert(m.get_setting("preset") == "EU/UK (Narrow)")
    # another preset's values select that preset by name
    _assert(_ask(c, frame(869618, 62500, 7, 5, 0)) == [bytes([0])])
    _assert(m.get_setting("preset") in ("Hungary", "Slovakia"), m.get_setting("preset"))
    # values of no preset: the custom configuration
    _assert(_ask(c, frame(869500, 125000, 9, 5)) == [bytes([0])])
    _assert(m.get_setting("preset") is None and m.radio()["sf"] == 9 and m.radio()["bw"] == 125.0)
    # refused: out of range, odd bandwidth, client repeat
    _assert(_ask(c, frame(869500, 125000, 13, 5)) == [bytes([1, 6])])
    _assert(_ask(c, frame(869500, 100000, 9, 5)) == [bytes([1, 6])])
    _assert(_ask(c, frame(869618, 62500, 8, 8, 1)) == [bytes([1, 6])])
    _assert(m.get_setting("preset") is None, "a refused command changes nothing")
    _ask(c, bytes([77, 1, 2]))
    _assert(c.unsupported[-1] == (77, 3), "an unknown command is remembered")
    print("radio params: ok")



def test_scope_and_advert_path():
    m, c = _setup()
    key = bytes(range(1, 17))
    _assert(_ask(c, bytes([cp.CMD_SET_FLOOD_SCOPE_KEY, 0]) + key) == [bytes([0])])
    _assert(m._scope_key() == key and m._scope_key("be") == key, "the phone's key wins")
    _assert(_ask(c, bytes([cp.CMD_SET_FLOOD_SCOPE_KEY, 1])) == [bytes([0])])
    _assert(m._scope_key("be") is None, "unscoped")
    _assert(_ask(c, bytes([cp.CMD_SET_FLOOD_SCOPE_KEY, 0])) == [bytes([0])])
    _assert(m._scope_key("be") is not None and m._scope_key("be") != key, "back to the badge's")
    _ask(c, bytes([cp.CMD_SET_FLOOD_SCOPE_KEY, 0]) + key)
    c.set_connected(False)
    _assert(m._scope_key() != key, "ends with the phone's session")
    c.set_connected(True)
    pub = bytes.fromhex(ALICE)
    _assert(_ask(c, bytes([cp.CMD_GET_ADVERT_PATH, 0]) + pub) == [bytes([1, 2])])
    m._nodes[ALICE] = {"adv_path": (1700000000, 2, b"\x72\xb5")}
    out = _ask(c, bytes([cp.CMD_GET_ADVERT_PATH, 0]) + pub)[0]
    _assert(out == struct.pack("<BIB", cp.RESP_ADVERT_PATH, 1700000000, 2) + b"\x72\xb5", out)
    print("scope and advert path: ok")



def test_path_hash_mode():
    import mcbadge_manager as mm
    from mcbadge_packet import encode_path_len
    mm.reset_desktop_prefs()
    m, c = _setup()
    _assert(m._flood_len() == encode_path_len(0, 2), "2-byte hashes by default")
    for mode in (0, 2, 1):
        _assert(_ask(c, bytes([cp.CMD_SET_PATH_HASH_MODE, 0, mode])) == [bytes([0])])
        _assert(m.get_setting("path_hash_mode") == mode)
        want = encode_path_len(0, mode + 1)
        _assert(m._flood_len() == want and m._route(None)[1] == want, mode)
    _assert(_ask(c, bytes([cp.CMD_SET_PATH_HASH_MODE, 0, 3])) == [bytes([1, 6])])
    info = _ask(c, bytes([cp.CMD_DEVICE_QUERY, 3]))[0]
    _assert(info[-1] == 1, "the device info reports the mode")
    print("path hash mode: ok")



def test_settings_screens_of_the_app():
    import mcbadge_manager as mm
    import mcbadge_scope
    mm.reset_desktop_prefs()
    m, c = _setup()
    ok = [bytes([0])]
    # other params: manual add, telemetry, location policy, multi-acks
    _assert(_ask(c, bytes([cp.CMD_SET_OTHER_PARAMS, 1, 0x15, 0, 1])) == ok)
    _assert(m.get_setting("auto_add_hops") == 0 and not m.get_setting("advert_position"))
    info = _ask(c, bytes([cp.CMD_APP_START]) + b"\x03" * 7 + b"test")[0]
    _assert(info[44:48] == bytes([1, 0, 0x15, 1]), info[44:48])
    _assert(_ask(c, bytes([cp.CMD_SET_OTHER_PARAMS, 0, 0, 1])) == ok)
    _assert(m.get_setting("auto_add_hops") == 5 and m.get_setting("advert_position"))
    # tuning and auto-add: kept and reported
    _assert(_ask(c, struct.pack("<BII", cp.CMD_SET_TUNING_PARAMS, 0, 1500)) == ok)
    _assert(_ask(c, bytes([cp.CMD_GET_TUNING_PARAMS])) == [struct.pack("<BII", 23, 0, 1500)])
    _assert(_ask(c, bytes([cp.CMD_SET_AUTOADD_CONFIG, 3, 2])) == ok)
    _assert(_ask(c, bytes([cp.CMD_GET_AUTOADD_CONFIG])) == [bytes([25, 3, 2])])
    _assert(_ask(c, bytes([cp.CMD_GET_ALLOWED_REPEAT_FREQ])) == [bytes([26])])
    # default flood scope = the badge's flood_scope setting (be by default)
    key_be = mcbadge_scope.region_key("be")
    key_nl = mcbadge_scope.region_key("nl")
    _assert(_ask(c, bytes([cp.CMD_GET_DEFAULT_FLOOD_SCOPE])) ==
            [bytes([28]) + cp._pad(b"be", 31) + key_be])
    _assert(_ask(c, bytes([cp.CMD_SET_DEFAULT_FLOOD_SCOPE]) + cp._pad(b"be", 31) + key_be) == ok)
    _assert(m.get_setting("flood_scope") == "be")
    _assert(_ask(c, bytes([cp.CMD_GET_DEFAULT_FLOOD_SCOPE])) ==
            [bytes([28]) + cp._pad(b"be", 31) + key_be])
    _assert(_ask(c, bytes([cp.CMD_SET_DEFAULT_FLOOD_SCOPE]) + cp._pad(b"nl", 31) + key_be) == [bytes([1, 6])])
    _assert(_ask(c, bytes([cp.CMD_SET_DEFAULT_FLOOD_SCOPE]) + cp._pad(b"nl", 31) + key_nl) == ok)
    _assert(m.get_setting("flood_scope") == "nl")
    _assert(_ask(c, bytes([cp.CMD_GET_DEFAULT_FLOOD_SCOPE])) ==
            [bytes([28]) + cp._pad(b"nl", 31) + key_nl])
    _assert(_ask(c, bytes([cp.CMD_SET_DEFAULT_FLOOD_SCOPE])) == ok and m.get_setting("flood_scope") == "")
    _assert(_ask(c, bytes([cp.CMD_GET_DEFAULT_FLOOD_SCOPE])) == [bytes([28])])
    print("settings screens of the app: ok")



def test_wifi_is_held_while_the_link_is_on():
    import sys, types
    class WifiService:
        wifi_busy = False
        @staticmethod
        def _acquire_busy():
            if WifiService.wifi_busy:
                return False
            WifiService.wifi_busy = True
            return True
    mod = types.ModuleType("mpos.net.wifi_service")
    mod.WifiService = WifiService
    saved = {k: sys.modules.get(k) for k in ("mpos", "mpos.net", "mpos.net.wifi_service")}
    sys.modules["mpos.net.wifi_service"] = mod
    sys.modules.setdefault("mpos", types.ModuleType("mpos"))
    sys.modules.setdefault("mpos.net", types.ModuleType("mpos.net"))
    try:
        m, c = _setup()
        WifiService.wifi_busy = True                    # WiFi is scanning, say
        _assert(not m._hold_wifi(True) and not m._wifi_held, "waits for WiFi")
        WifiService.wifi_busy = False
        _assert(m._hold_wifi(True) and WifiService.wifi_busy, "held: the OS cannot start WiFi")
        _assert(m._hold_wifi(True), "holding twice is fine")
        m._stop_companion()
        _assert(not WifiService.wifi_busy and not m._wifi_held, "released with the link")
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    print("WiFi is held while the link is on: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
