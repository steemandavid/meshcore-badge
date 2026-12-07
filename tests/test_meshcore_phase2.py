"""Desktop CPython tests for the phase 2 features of MeshCoreManager.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_phase2.py

Mute, blocked senders, sorting, renaming, retention, quiet hours, the clock learned from
adverts, automatic contacts, resend and give up, the position in an advert, and export/import.
"""

import json
import os
import struct
import tempfile
import time

if not hasattr(time, "ticks_ms"):          # MicroPython API, absent on desktop CPython
    time.ticks_ms = lambda: int(time.time() * 1000)
    time.ticks_diff = lambda a, b: a - b

import mcbadge_manager as mm
import mcbadge_advert
from mcbadge_manager import MeshCoreManager as M
from mcbadge_channel import PUBLIC_CHANNEL

REAL = 1796490000                            # a real time (2026-12-05)
PUB = "ab" * 32
HIST = tempfile.mkdtemp(prefix="meshcore_p2_")
mm.HISTORY_DIR = HIST


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def _fresh(unset_clock=True, keep=False):
    """A new manager; `keep` = the same badge rebooted, else a badge without app data."""
    M._instance = None
    if not keep:
        mm.reset_desktop_prefs()
    m = M.get_instance()
    if unset_clock:                          # the badge as it boots: no time at all
        m._wall_s = lambda: 100
        m._uptime_s = lambda: 100
    return m


def _group(m, channel, sender, text, ts, hops=0):
    payload = mm.encode_group_text(channel, sender, text, ts)
    path = bytes([0x11]) * hops
    pkt = mm.MeshCorePacket(mm.make_header(mm.ROUTE_TYPE_FLOOD, mm.PAYLOAD_TYPE_GRP_TXT),
                            mm.encode_path_len(hops), path, payload)
    m._ingest(pkt.to_bytes(), rssi=-80, snr=6.0)


def _advert(m, pk0, kind, name, ts, hops=0):
    payload = bytes([pk0]) + bytes(range(1, 32)) + struct.pack("<I", ts) + b"\x00" * 64 \
        + bytes([kind | 0x80]) + name.encode()
    pkt = mm.MeshCorePacket(mm.make_header(mm.ROUTE_TYPE_FLOOD, mm.PAYLOAD_TYPE_ADVERT),
                            mm.encode_path_len(hops), bytes([0x22]) * hops, payload)
    m._ingest(pkt.to_bytes(), rssi=-90, snr=5.0)
    return "%02x" % pk0 + bytes(range(1, 32)).hex()


def test_muted_channel_and_blocked_sender():
    m = _fresh()
    _assert(m.add_channel("mute", "")[0])
    _group(m, m.get_channel("#mute"), "amy", "one", 10)
    _assert(m.get_unread("#mute") == 1)
    _assert(m.set_muted("#mute", True)[0] and m.is_muted("#mute"))
    _group(m, m.get_channel("#mute"), "bob", "two", 11)
    _assert(m.get_unread("#mute") == 1, "a muted channel must not count unread")
    _assert([x["text"] for x in m.get_messages("#mute")] == ["one", "two"], "but keeps them")
    _assert(m.get_messages("#mute")[1]["hops"] == 0 and m.get_messages("#mute")[1]["snr"] == 6.0)
    _assert(m.set_blocked("amy", True)[0] and m.is_blocked("amy"))
    _group(m, m.get_channel("#mute"), "amy", "three", 12)
    _group(m, m.get_channel("#mute"), "bob", "four", 13, hops=2)
    _assert([x["text"] for x in m.get_messages("#mute")] == ["one", "two", "four"])
    _assert(m.get_messages("#mute")[2]["hops"] == 2)
    _assert(m.set_blocked("amy", False)[0] and not m.is_blocked("amy"))
    _assert(m.get_setting("blocked_senders") == [])
    print("mute and blocked senders: ok")


def test_sorting_and_renaming():
    m = _fresh()
    for n in ("zulu", "alpha"):
        _assert(m.add_channel(n, "")[0])
    _assert(m.get_channel_names() == ["Public", "#zulu", "#alpha"])
    _assert(m.set_setting("channel_sort", "name")[0])
    _assert(m.get_channel_names() == ["#alpha", "Public", "#zulu"])
    _group(m, m.get_channel("#zulu"), "amy", "hi", 5)
    _assert([c["title"] for c in m.get_conversations()[:2]] == ["#zulu", "#alpha"])
    _assert(m.set_setting("chats_sort", "name")[0])
    _assert([c["title"] for c in m.get_conversations()] == ["#alpha", "#zulu", "Public"])
    _assert(m.set_setting("chats_sort", "bogus")[0] is False)
    # renaming: a private channel only
    _assert(m.create_private_channel("crew")[0])
    _group(m, m.get_channel("crew"), "amy", "secret", 6)   # one unread
    _assert(m.set_channel_opt("crew", "muted", True)[0])
    ok, err = m.rename_channel("crew", "night shift")
    _assert(ok, err)
    _assert(m.get_channel("crew") is None and m.get_channel("night shift") is not None)
    _assert(m.get_channel("night shift").kind == "private")
    _assert([x["text"] for x in m.get_messages("night shift")] == ["secret"])
    _assert(m.get_unread("night shift") == 1 and m.is_muted("night shift"),
            (m.get_unread("night shift"), m.is_muted("night shift")))
    _assert(m.channel_uri("night shift").startswith("meshcore://channel/add?name=night+shift&secret="))
    _assert(not m.rename_channel("#zulu", "x")[0])
    _assert(not m.rename_channel("night shift", "#x")[0])
    _assert(not m.rename_channel("night shift", "zulu")[0], "taken (ignoring the #)")
    _assert(not m.rename_channel("night shift", "x" * 24)[0])
    again = _fresh(keep=True)
    _assert(again.get_channel("night shift") is not None, "the renamed channel came back")
    _assert([x["text"] for x in again.get_messages("night shift")] == ["secret"])
    print("sorting and renaming: ok")


def test_retention_needs_a_real_clock():
    m = _fresh()
    ch = m.get_channel("Public")
    _group(m, ch, "amy", "old", REAL - 40 * 86400)
    _group(m, ch, "amy", "new", REAL - 10)
    _assert(m.set_setting("retention_d", 30)[0])
    _assert(m.apply_retention() == 0, "no clock: nothing may be dropped")
    _assert(len(m.get_messages("Public")) == 2)
    # the OS synced the clock (or adverts did): now ages mean something
    m._wall_s = lambda: REAL
    _assert(m.apply_retention() == 1)
    _assert([x["text"] for x in m.get_messages("Public")] == ["new"])
    # a message without a real time (from a node with an unset clock) is never "old"
    _group(m, ch, "bob", "unset", 5000)
    _assert(m.apply_retention() == 0 and len(m.get_messages("Public")) == 2)
    # a channel of its own keeps longer than the rest
    _assert(m.set_channel_opt("Public", "retention_d", 60)[0])
    _group(m, ch, "amy", "older", REAL - 40 * 86400)
    _assert(m.apply_retention() == 0 and len(m.get_messages("Public")) == 3)
    print("retention: ok")


def test_clock_from_adverts_and_quiet_hours():
    m = _fresh()
    _assert(m.now_s() is None and not m.in_quiet_hours())
    _assert(m.set_setting("quiet_start", 22)[0] and m.set_setting("quiet_end", 7)[0])
    up = [1000]
    m._uptime_s = lambda: up[0]
    _advert(m, 0xA1, 1, "one", REAL + 1000)            # real time, once
    _assert(m.now_s() is None, "one advert is not proof")
    _advert(m, 0xB2, 2, "rep", REAL + 1002)            # agrees
    _assert(abs(m.now_s() - (REAL + 1000)) <= 5, m.now_s())
    hour = time.localtime(m.now_s())[3]
    _assert(m.in_quiet_hours() == mm.mcbadge_settings.in_quiet_hours(22, 7, hour))
    up[0] += 4 * 86400
    _assert(m._clock.now(100, up[0]) is None, "not confirmed for three days")
    print("clock: ok")


def test_automatic_contacts_and_details():
    m = _fresh(unset_clock=False)
    pub = _advert(m, 0xC3, 1, "near", REAL, hops=1)
    _assert(not m.is_contact(pub), "off by default")
    _assert(m.set_setting("auto_add_hops", 1)[0])
    pub2 = _advert(m, 0xD4, 1, "far", REAL, hops=3)
    pub3 = _advert(m, 0xE5, 2, "repeater", REAL, hops=1)
    pub4 = _advert(m, 0xF6, 1, "close", REAL, hops=1)
    _assert(not m.is_contact(pub2) and not m.is_contact(pub3) and m.is_contact(pub4))
    c = m.get_contact(pub4)
    _assert(c["lat"] is None and c["advert_ts"] == REAL and c["hops"] == 1)
    m._contacts[pub4]["path"] = b"\x11"
    m.reset_path(pub4)
    _assert(m.get_contact(pub4)["path"] is None)
    print("automatic contacts: ok")


def test_resend_and_give_up():
    m = _fresh(unset_clock=False)
    msg = {"text": "first"}
    rec = {"kind": "dm", "pubkey": PUB, "msg": msg, "attempt": 0, "direct": True,
           "sent_ms": M._now_ms(), "acks": []}
    m._retries.append(rec)
    _assert(m.pending_dm(msg) is rec)
    _assert(m.give_up_dm(PUB, msg) and msg.get("failed") and m.pending_dm(msg) is None)
    _assert(not m.give_up_dm(PUB, msg))
    print("resend and give up: ok")


def test_position_in_the_advert():
    m = _fresh()
    _assert(m.position() is None)
    _assert(m.set_setting("lat", "51,0234")[0] and m.set_setting("lon", "3.5")[0])
    _assert(m.position() == (51.0234, 3.5))
    _assert(m.set_setting("lat", "95")[0] is False and m.set_setting("lat", "x")[0] is False)
    app = mcbadge_advert.build_advert_appdata(1, "badge", lat=51.0234, lon=3.5)
    payload = mcbadge_advert.assemble_advert_payload(bytes(32), REAL, bytes(64), app)
    adv = mcbadge_advert.parse_advert(payload)
    _assert(abs(adv["lat"] - 51.0234) < 1e-5 and abs(adv["lon"] - 3.5) < 1e-5)
    print("position: ok")


def test_export_import():
    m = _fresh(unset_clock=False)
    _assert(m.add_contact(PUB, "amy")[0] and m.set_favorite(PUB, True))
    _assert(m.create_private_channel("crew")[0])
    _assert(m.set_setting("dm_attempts", 2)[0] and m.set_muted("crew", True)[0])
    path = os.path.join(HIST, "config.json")
    ok, info = m.export_config(path)
    _assert(ok, info)
    data = json.load(open(path))
    amy = [c for c in data["contacts"] if c.get("pubkey", c.get("key")) == PUB or c.get("name") == "amy"]
    _assert("identity_prv" not in json.dumps(data) and amy and amy[0]["fav"] is True, data["contacts"])
    _assert(data["settings"]["dm_attempts"] == 2 and data["channel_opts"]["crew"]["muted"] is True)
    other = _fresh()
    ok, summary = other.import_config(path)
    _assert(ok, summary)
    _assert(other.is_contact(PUB) and other.is_favorite(PUB) and other.get_contact(PUB)["name"] == "amy")
    _assert(other.get_channel("crew").secret == m.get_channel("crew").secret and other.is_muted("crew"))
    _assert(other.get_setting("dm_attempts") == 2)
    ok, summary = other.import_config(path)
    _assert(ok and "0 added" in summary, summary)       # nothing twice
    _assert(not other.import_config(os.path.join(HIST, "nope.json"))[0])
    print("export and import: ok")


def test_new_node_notification():
    import sys
    import types
    posted = []
    fake = types.ModuleType("mpos")
    fake.Notification = lambda **kw: kw
    fake.NotificationManager = types.SimpleNamespace(notify=lambda n: posted.append(n))
    fake.get_foreground_app = lambda: "some.other.app"
    saved = sys.modules.get("mpos")
    sys.modules["mpos"] = fake
    try:
        m = _fresh(unset_clock=False)
        # an earlier test sets quiet hours 22-7 in the shared prefs: after 22:00 this one failed
        _assert(m.set_setting("quiet_start", 0)[0] and m.set_setting("quiet_end", 0)[0])
        _advert(m, 0x31, 1, "first", REAL)
        _assert(posted == [], "off by default")
        _assert(m.set_setting("notify_new_node", True)[0])
        _advert(m, 0x32, 1, "second", REAL, hops=2)
        _assert(len(posted) == 1 and posted[0]["title"] == "New node: second", posted)
        _assert(posted[0]["text"] == "2 hops away" and posted[0]["notification_id"] == "meshcore-newnode")
        _advert(m, 0x32, 1, "second", REAL + 60, hops=2)          # heard again: not new
        _advert(m, 0x33, 2, "a repeater", REAL)                    # not a chat node
        _assert(len(posted) == 1)
        _advert(m, 0x34, 1, "third", REAL)
        _assert(posted[-1]["text"] == "direct, and 1 more since the start", posted[-1])
        fake.get_foreground_app = lambda: mm.MESHCORE_APP
        _advert(m, 0x35, 1, "fourth", REAL)
        _assert(len(posted) == 2, "not while the app is in front")
    finally:
        if saved is None:
            del sys.modules["mpos"]
        else:
            sys.modules["mpos"] = saved
    print("new node notification: ok")



def test_imported_channel_options_are_checked():
    m = _fresh(unset_clock=False)
    _assert(m.set_channel_opt("Public", "retention_d", "7")[0] and m.retention_days("Public") == 7)
    _assert(not m.set_channel_opt("Public", "retention_d", "a week")[0])
    _assert(not m.set_channel_opt("Public", "bogus", 1)[0])
    # a value stored by an older version or a hand-edited file does not stop the app
    with mm._PrefsEdit() as (p, ed):
        ed.put_dict("channel_opts", {"Public": {"retention_d": "x"}})
    again = _fresh(unset_clock=False, keep=True)
    _assert(again.retention_days("Public") == again.get_setting("retention_d"))
    print("imported channel options are checked: ok")



def test_contact_limit():
    m = _fresh(unset_clock=False)
    events = []
    m.add_subscriber(lambda ev, data: events.append(ev))
    _assert(m.set_setting("max_contacts", 10)[0])
    for i in range(10):
        _assert(m.add_contact("%064x" % (i + 1), "c%d" % i)[0])
    ok, err = m.add_contact("%064x" % 99, "one too many")
    _assert(not ok and "full" in err, err)
    m.add_contact("%064x" % 98, "and another")
    _assert(events.count("contacts_full") == 1, "said once, not for every advert")
    _assert(m.add_contact("%064x" % 1, "already one")[0], "an existing contact is fine")
    print("contact limit: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
