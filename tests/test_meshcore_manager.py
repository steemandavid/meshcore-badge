"""Desktop CPython tests for MeshCoreManager's logic that needs no radio: the radio watchdog,
the DM retry rounds, and what must stop when a contact is removed.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_manager.py

The manager imports machine/mpos when it can and goes to "simulation mode" without them, so
these run anywhere.
"""

import time

if not hasattr(time, "ticks_ms"):          # MicroPython API, absent on desktop CPython
    time.ticks_ms = lambda: int(time.time() * 1000)
    time.ticks_diff = lambda a, b: a - b
if not hasattr(time, "sleep_ms"):
    time.sleep_ms = lambda ms: None

import mcbadge_manager as mm
from mcbadge_manager import MeshCoreManager, plan_retry


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def _fresh(keep=False):
    """A new manager; `keep` = the same badge rebooted, else a badge without app data."""
    MeshCoreManager._instance = None
    if not keep:
        mm.reset_desktop_prefs()
    return MeshCoreManager.get_instance()


def test_reinit_waits_for_a_running_bringup():
    m = _fresh()
    m._running = True               # the service is on: the watchdog works
    m._bringup_in_progress = True          # the radio init thread is configuring the chip
    m._attempt_reinit(10 ** 12)
    _assert(m._reinit_count == 0, "the watchdog reset the radio under a running bring-up")
    m._bringup_in_progress = False
    m._attempt_reinit(10 ** 12)            # (fails on a desktop: no radio. That is fine)
    _assert(m._reinit_count == 1)
    _assert(m._bringup_in_progress is False, "the flag must be released after a failed re-init")
    m._attempt_reinit(10 ** 12)            # within the back-off window: rate limited
    _assert(m._reinit_count == 1)
    print("watchdog vs bring-up: ok")


def _rec(attempt, direct):
    return {"kind": "dm", "pubkey": "ab" * 32, "attempt": attempt, "direct": direct, "acks": []}


def test_dm_retry_rounds():
    # flood round: 4 sends, then the message is failed
    _assert(plan_retry(_rec(0, False)) == ("resend", False))
    _assert(plan_retry(_rec(2, False)) == ("resend", False))
    _assert(plan_retry(_rec(3, False)) == ("give_up", False))
    # direct round: the route survives a single miss, only the last miss clears it
    _assert(plan_retry(_rec(0, True)) == ("resend", False))
    _assert(plan_retry(_rec(2, True)) == ("resend", False))
    _assert(plan_retry(_rec(3, True)) == ("resend", True))
    # configurable, within the 2 bits the attempt field has on the air
    _assert(plan_retry(_rec(0, False), 1) == ("give_up", False))
    _assert(plan_retry(_rec(0, True), 1) == ("resend", True))
    _assert(plan_retry(_rec(1, True), 2) == ("resend", True))
    _assert(plan_retry(_rec(0, False), 9) == ("resend", False))
    _assert(plan_retry(_rec(2, False), 9) == ("resend", False))
    _assert(plan_retry(_rec(3, False), 9) == ("give_up", False))
    print("retry rounds: ok")


def test_retry_tick_walks_the_rounds():
    m = _fresh()
    pub = "cd" * 32
    m._contacts[pub] = {"pubkey": pub, "name": "other", "path": b"\x11", "path_raw": 1}
    sent = []
    m._tx_dm = lambda rec: sent.append((rec["attempt"], bool(m._contacts[pub].get("path"))))
    old = mm.DM_MAX_SENDS
    msg = {"text": "hi"}
    rec = {"kind": "dm", "pubkey": pub, "msg": msg, "attempt": 3, "direct": True,
           "sent_ms": mm.MeshCoreManager._now_ms() - 99999, "acks": [], "ts": 1000}
    m._retries.append(rec)
    m._retry_tick()
    _assert(sent == [(0, False)], sent)             # route cleared, round restarts as flood
    _assert(rec["ts"] == 1001, "round 2 is new to the repeaters: one second later")
    _assert(m._contacts[pub]["path"] is None and rec in m._retries)
    # the flood round runs out of attempts -> failed, not resent
    for attempt in (0, 1, 2, 3):
        rec.update({"attempt": attempt, "direct": False,
                    "sent_ms": mm.MeshCoreManager._now_ms() - 99999})
        m._retry_tick()
    _assert([s[0] for s in sent] == [0, 1, 2, 3], sent)
    _assert(msg.get("failed") is True and not m._retries)
    # too soon: nothing is resent before the retry period
    sent[:] = []
    rec2 = {"kind": "dm", "pubkey": pub, "msg": {}, "attempt": 0, "direct": True,
            "sent_ms": mm.MeshCoreManager._now_ms(), "acks": []}
    m._retries.append(rec2)
    m._retry_tick()
    _assert(sent == [] and m._retries == [rec2])
    print("retry tick: ok")


def test_removing_a_contact_stops_its_pending_dm():
    m = _fresh()
    pub = "ef" * 32
    other = "99" * 32
    m._contacts[pub] = {"pubkey": pub, "name": "gone"}
    m._contacts[other] = {"pubkey": other, "name": "stays"}
    msg, msg2 = {"text": "a"}, {"text": "b"}
    rec = {"kind": "dm", "pubkey": pub, "msg": msg, "attempt": 0, "acks": ["aa", "ab"]}
    rec2 = {"kind": "dm", "pubkey": other, "msg": msg2, "attempt": 0, "acks": ["cc"]}
    m._retries += [rec, rec2]
    m._pending_acks.update({"aa": (pub, msg), "ab": (pub, msg), "cc": (other, msg2)})
    m._pending_order += ["aa", "ab", "cc"]
    _assert(m.remove_contact(pub))
    _assert(m._retries == [rec2], "the removed contact's DM is still going to be resent")
    _assert(sorted(m._pending_acks) == ["cc"] and m._pending_order == ["cc"])
    # an ack for the removed contact is simply ignored now
    _assert(m._mark_delivered(b"\xaa\xaa\xaa\xaa") is False)
    print("remove contact: ok")


def test_text_limit():
    _assert(mm.MAX_TEXT_LEN == 150)
    _assert(mm.check_text("x" * 150) is None)
    _assert(mm.check_text("  ok  ") is None and mm.check_text("   ") == "empty message")
    _assert("characters" in mm.check_text("x" * 151))
    _assert("characters" in mm.check_text("ok\n" + "y" * 151))
    # 150 accented characters are 300 bytes: too long for the firmware, so refused by size
    _assert("bytes" in mm.check_text("\u00e9" * 150), mm.check_text("\u00e9" * 150))
    _assert(mm.check_text("\u00e9" * 80) is None)
    print("text limit: ok")


def test_channel_history_survives_a_restart():
    import tempfile
    d = tempfile.mkdtemp(prefix="meshcore_hist_")
    mm.HISTORY_DIR = d
    try:
        m = _fresh()
        _assert(m.add_channel("test", "")[0])
        m.send_group_text("#test", "first")
        _assert(m._dirty_channels == {"#test"})
        m._last_hist_flush_ms = 0
        m._flush_channels()
        _assert(not m._dirty_channels)
        _assert(not [n for n in __import__("os").listdir(d) if n.endswith(".tmp")])
        again = _fresh(keep=True)               # a new boot: the channel comes back by itself
        _assert(again.get_channel("#test") is not None or again.add_channel("test", "")[0])
        _assert([x["text"] for x in again.get_messages("#test")] == ["first"])
        # the Chats tab: newest conversation first, unread counted, contacts included
        again._bump_unread("#test")
        pub = "12" * 32
        again._contacts[pub] = {"pubkey": pub, "name": "alice"}
        again._dm_messages[pub] = [{"ts": 2**32, "text": "hi", "incoming": True, "sender": "alice"}]
        convs = again.get_conversations()
        _assert([c["key"] for c in convs] == [pub, "#test", "Public"], convs)
        _assert(convs[0]["kind"] == "dm" and convs[0]["last_text"] == "alice: hi")
        _assert(convs[1]["unread"] == 1 and convs[1]["last_text"] == "badge: first", convs[1])
        _assert(convs[2]["last_ts"] == 0)          # never used: sorts last
        again.mark_all_read()
        _assert(not again._unread)
        # removing a channel removes its history file
        _assert(again.remove_channel("#test"))
        third = _fresh()
        _assert(third.add_channel("test", "")[0] and third.get_messages("#test") == [])
    finally:
        mm.HISTORY_DIR = None
    print("channel history: ok")


def test_private_channel_and_favorites():
    m = _fresh()
    ok, err = m.create_private_channel("crew")
    _assert(ok, err)
    ch = m.get_channel("crew")
    _assert(ch is not None and ch.kind == "private" and ch.psk_b64)
    uri = m.channel_uri("crew")
    _assert(uri.startswith("meshcore://channel/add?name=crew&secret="))
    _assert(m.channel_uri("Public") is not None)
    other = _fresh()
    _assert(other.add_channel(uri)[0], "joining from the link failed")   # name comes from the link
    _assert(other.get_channel("crew").secret == ch.secret)
    _assert(not other.add_channel("crew", uri)[0])                       # already there
    # the link in the key field, with the name typed next to it
    _assert(other.add_channel("team link", "  " + uri + " ")[0])
    _assert(other.get_channel("team link").secret == ch.secret)
    _assert(not other.add_channel("", "meshcore://channel/add?secret=00")[0])
    # a form can ask first, and nothing is added by asking
    _assert(other.can_add_channel("team", uri) == (True, None))
    _assert(other.can_add_channel("team link", uri) == (False, "you already have 'team link'"))
    _assert(other.can_add_channel("crew", "") == (True, None))    # a bare name is a #channel
    _assert(other.can_add_channel("", "")[0] is False)
    _assert(not other.can_add_channel("", "nope")[0])
    _assert(other.can_add_channel("x", "0123456789abcdef0123456789abcdef") == (True, None))
    _assert(other.get_channel("team") is None)
    _assert(not other.add_channel("bad", "meshcore://contact/add?name=x")[0])
    ok, err = m.add_channel("bad", "not a key")
    _assert(not ok and err)
    _assert(m.add_channel("x", "")[0] and m.get_channel("#x").kind == "hashtag")
    _assert(m.channel_uri("nothing") is None)
    # favorites sort first and survive a reload of the contact list
    for name, pub in (("zoe", "aa" * 32), ("amy", "bb" * 32)):
        _assert(m.add_contact(pub, name)[0])
    _assert(m.set_favorite("aa" * 32, True))
    _assert([c["name"] for c in m.get_contacts()] == ["zoe", "amy"])
    _assert(m.is_favorite("aa" * 32) and not m.is_favorite("bb" * 32))
    print("private channels and favorites: ok")


def test_discovered_keeps_every_node_type():
    import struct
    m = _fresh()
    for pk0, kind, name in ((0xA1, 2, "Repeater"), (0xB2, 3, "Room"), (0xC3, 4, "Sensor"),
                            (0xD4, 1, "Chat"), (0xE5, 1, "")):
        payload = bytes([pk0]) + bytes(range(31)) + struct.pack("<I", 1) + b"\x00" * 64 \
            + bytes([kind | 0x80]) + name.encode()
        pkt = mm.MeshCorePacket(mm.make_header(mm.ROUTE_TYPE_FLOOD, mm.PAYLOAD_TYPE_ADVERT),
                                mm.encode_path_len(0), b"", payload)
        m._ingest(pkt.to_bytes(), rssi=-90, snr=5)
    nodes = m.get_discovered()
    found = {n["name"]: n for n in nodes}
    _assert({n["type_name"] for n in nodes} == {"repeater", "room", "sensor", "chat"}, nodes)
    _assert(len(nodes) == 5, [n["name"] for n in nodes])
    _assert(found["chat e5"]["type_name"] == "chat")          # it advertised no name
    # a packet that arrived damaged (an impossible type, undecodable "name") is not a node
    payload = bytes([0x72]) + bytes(range(1, 32)) + struct.pack("<I", 1) + b"\x00" * 64 \
        + bytes([0x8F]) + bytes([0xF5, 0x0E, 0xA1])
    before = len(m.get_discovered())
    m._ingest(mm.MeshCorePacket(mm.make_header(mm.ROUTE_TYPE_FLOOD, mm.PAYLOAD_TYPE_ADVERT),
                                mm.encode_path_len(0), b"", payload).to_bytes(), rssi=-114, snr=-12)
    _assert(len(m.get_discovered()) == before)
    payload = bytes([0x72]) + bytes(range(1, 32)) + struct.pack("<I", 1) + b"\x00" * 64 \
        + bytes([0x82])                          # a repeater that advertises no name
    m._ingest(mm.MeshCorePacket(mm.make_header(mm.ROUTE_TYPE_FLOOD, mm.PAYLOAD_TYPE_ADVERT),
                                mm.encode_path_len(0), b"", payload).to_bytes(), rssi=-90, snr=6)
    _assert(m.get_node("72" + bytes(range(1, 32)).hex())["name"] == "repeater 72")
    print("discovered: ok")


def test_watchdog_confirms_a_silent_chip_before_resetting():
    """A single status read of 0x00 is not a wedged radio: on the badges it happened about
    every 20 minutes and each one cost a CH32 reset, until the watchdog learned to ask again."""
    class FakeRadio:
        def __init__(self, answers):
            self.answers = list(answers)
            self.reads = 0

        def getStatus(self):
            self.reads += 1
            return self.answers.pop(0) if self.answers else 0x50

        def clearIrqStatus(self):
            pass

        def startReceive(self):
            pass

    was = mm.simulation_mode
    mm.simulation_mode = False
    try:
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        m._radio = FakeRadio([0x00, 0x50])        # one failed read, then a healthy chip
        m._rx_watchdog()
        _assert(m._reinit_count == 0 and m._spi_glitches == 1)
        _assert(m._last_status_byte == 0x50 and m._radio.reads == 2)
        _assert(m.radio_status()["spi_glitches"] == 1)
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        m._radio = FakeRadio([0x00, 0x00, 0x50])  # two failed reads: still not believed
        m._rx_watchdog()
        _assert(m._reinit_count == 0 and m._spi_glitches == 1 and m._radio.reads == 3)
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        m._radio = FakeRadio([0x00] * 6)           # silent for the whole half second: wedged
        m._rx_watchdog()
        _assert(m._reinit_count == 1 and m._spi_glitches == 0)
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        m._radio = FakeRadio([0x00] * 3 + [0x50])  # silent briefly, then fine again
        m._rx_watchdog()
        _assert(m._reinit_count == 0 and m._spi_glitches == 1 and m._radio.reads == 4)
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        m._radio = FakeRadio([0x30, 0x30, 0x30, 0x30, 0x30, 0x30])   # standby: re-arm twice
        m._rx_watchdog()
        _assert(m._reinit_count == 0 and m._rx_bad == 1 and m._radio.reads == 1)
    finally:
        mm.simulation_mode = was
    print("watchdog confirms a silent chip: ok")


def test_radio_that_never_brought_up_is_retried():
    """At boot the radio init thread could not be created ('can't create thread'), and then
    nothing ever tried again: no radio object, so the watchdog skipped it, and the radio stayed
    off until it was restarted by hand."""
    was = mm.simulation_mode
    mm.simulation_mode = False
    try:
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._running = True
        _assert(m._radio is None and not m._radio_ready)
        m._rx_watchdog()                      # the worker's idle call
        _assert(m._reinit_count == 1, "the watchdog skipped a manager whose bring-up never ran")
        m._last_reinit_ms = mm.MeshCoreManager._now_ms()      # inside the back-off window
        m._rx_watchdog()
        _assert(m._reinit_count == 1, "must stay rate limited")
        m._bringup_in_progress = True         # and must not stack on a running bring-up
        m._last_reinit_ms = None
        m._rx_watchdog()
        _assert(m._reinit_count == 1)
    finally:
        mm.simulation_mode = was
    print("radio without bring-up is retried: ok")


def test_no_transmit_to_a_silent_chip():
    """A transmit to a silent chip blocks the worker in the driver for minutes (its SPI command
    timeout), and the watchdog lives in that same thread. So the chip is asked first."""
    class SilentRadio:
        def __init__(self, status):
            self.status = status
            self.sent = []

        def getStatus(self):
            return self.status

        def send(self, raw):
            self.sent.append(raw)
            return (len(raw), 0)

        def clearIrqStatus(self):
            pass

        def startReceive(self):
            pass

    was = mm.simulation_mode
    mm.simulation_mode = False
    try:
        m = _fresh()
        m._radio_ready = True
        r = SilentRadio(0x00)
        m._radio = r
        _assert(m._enqueue_tx(b"\x15\x00abc") is None)
        m._last_reinit_ms = mm.MeshCoreManager._now_ms()
        _assert(m._transmit(b"\x15\x00abc") is False)
        _assert(r.sent == [], "a packet was handed to a chip that does not answer")
        _assert(m.radio_status()["silent_tx"] == 1)
        _assert(m._last_reinit_ms is None, "the watchdog should not wait out its back-off now")
        _assert(not m._radio_lock.locked(), "the radio lock must be released on that path")
        r2 = SilentRadio(0x52)
        m._radio = r2
        m._rf_sw = None
        _assert(m._transmit(b"\x15\x00abc") is True and len(r2.sent) == 1)
    finally:
        mm.simulation_mode = was
    print("no transmit to a silent chip: ok")


def test_queued_packet_waits_before_it_goes_out():
    """An answer sent at once is on the air before the other side listens again (it only starts
    listening about 120 ms after its own transmit): two of three DM acknowledgements in a row
    were sent like that, and missed."""
    m = _fresh()
    now = mm.MeshCoreManager._now_ms()
    for _ in range(40):
        m._enqueue_tx(b"packet")
    dues = [due for _, due in m._tx_queue]
    _assert(all(now + mm.TX_DELAY_MIN_MS <= d <= mm.MeshCoreManager._now_ms() + mm.TX_DELAY_MAX_MS for d in dues),
            "a packet was due too early or too late")
    _assert(len(set(dues)) > 5, "the delay should be at random, or two nodes collide")
    _assert([raw for raw, _ in m._tx_queue] == [b"packet"] * 40)
    print("queued packet waits: ok")


def test_latched_rx_timeout_flag_starts_listening_again():
    """Seen on badge #1: status RX for 21 minutes and not one packet received, with the chip's
    RX timeout flag (0x0020) left set. DIO1 only carries RX_DONE, so the poller never looked.
    The watchdog now does, and starts receiving again."""
    class Radio:
        def __init__(self, irq):
            self.irq_status = irq
            self.rearmed = 0

        def getStatus(self):
            return 0x52

        def getIrqStatus(self):
            return self.irq_status

        def clearIrqStatus(self):
            self.irq_status = 0

        def startReceive(self):
            self.rearmed += 1

        def clearDio1Action(self):
            pass

    was = mm.simulation_mode
    mm.simulation_mode = False
    try:
        m = _fresh()
        m._running = True               # the service is on: the watchdog works
        m._radio_ready = True
        r = Radio(0x0020)
        m._radio = r
        m._rx_watchdog()
        _assert(r.rearmed == 1 and m._rx_timeouts == 1 and m._reinit_count == 0)
        m._last_rx_check_ms = 0
        m._rx_watchdog()                        # nothing left to do now
        _assert(r.rearmed == 1 and m._rx_timeouts == 1)
        r = Radio(0x0080)                       # a packet is being received right now: hands off
        m._radio = r
        m._last_rx_check_ms = 0
        m._rx_watchdog()
        _assert(r.rearmed == 0 and m._rx_timeouts == 1)
        _assert(m.radio_status()["rx_timeouts"] == 1)
    finally:
        mm.simulation_mode = was
    print("latched RX timeout flag: ok")



def test_silent_chip_keeps_the_packet():
    m = _fresh()
    m._tx_queue = [(b"pkt", 0)]

    def silent_tx(raw):
        m._tx_silent = True
        m._running = False                 # one round of the worker loop
    m._transmit = silent_tx
    m._running = m._worker_running = True
    m._process_loop()
    _assert(m._tx_queue and m._tx_queue[0][0] == b"pkt" and m._tx_holds == 1, m._tx_queue)
    _assert(m._worker_running is False)
    m._tx_holds = mm.TX_SILENT_HOLDS       # waited long enough: dropped
    m._running = True
    m._process_loop()
    _assert(m._tx_queue == [] and m._tx_holds == 0, m._tx_queue)
    print("silent chip keeps the packet: ok")


def test_worker_survives_an_error():
    m = _fresh()
    calls = []

    def boom():
        calls.append(1)
        if len(calls) == 1:
            raise IndexError("list index out of range")
        m._running = False
        return False
    m._rx_pending = boom
    m._tx_queue = [(b"pkt", 0)]
    m._transmit = lambda raw: True
    m._running = m._worker_running = True
    m._process_loop()
    _assert(len(calls) == 2, "the loop went on after the error")
    _assert(m._worker_running is False, "a later start() can make a new worker")
    print("worker survives an error: ok")


def test_identity_change_forgets_secrets():
    m = _fresh()
    m._contacts = {"ab" * 32: {"pubkey": "ab" * 32, "name": "a", "secret": b"s" * 32}}
    m._nodes = {"cd" * 32: {"pubkey": "cd" * 32, "secret": b"t" * 32}}
    m._managed = {"ef" * 32: {"secret": b"u" * 32}}
    msg = {"text": "hi", "failed": False}
    m._retries = [{"kind": "dm", "pubkey": "ab" * 32, "msg": msg}]
    m._save_history = lambda pub: None
    m._identity_changed()
    _assert(m._contacts["ab" * 32]["secret"] is None and m._nodes["cd" * 32]["secret"] is None)
    _assert(m._managed == {} and m._retries == [] and msg["failed"] is True)
    print("identity change forgets secrets: ok")



def test_dm_history_moves_out_of_the_preferences():
    import os
    import tempfile
    d = tempfile.mkdtemp(prefix="meshcore_dm_")
    mm.HISTORY_DIR = d
    try:
        pub = "ab" * 32
        mm.reset_desktop_prefs()
        mm._FALLBACK_PREFS.data["contacts"] = {pub: {"name": "amy", "type": 1}}
        mm._FALLBACK_PREFS.data["dm_history"] = {pub: [{"text": "old", "ts": 1, "incoming": True}]}
        m = _fresh(keep=True)                  # 0.9.3 data, first start of the new version
        _assert([x["text"] for x in m.get_dm_messages(pub)] == ["old"])
        _assert(not mm._FALLBACK_PREFS.data.get("dm_history"), "moved, not kept twice")
        _assert(any(n.startswith("dm-") for n in os.listdir(d)), os.listdir(d))
        m._dm_messages[pub].append({"text": "new", "ts": 2, "incoming": False})
        m._dirty_history.add(pub)
        m._flush_dirty_history()
        again = _fresh(keep=True)
        _assert([x["text"] for x in again.get_dm_messages(pub)] == ["old", "new"])
        again.remove_contact(pub)
        _assert(not any(n.startswith("dm-") for n in os.listdir(d)), "removed with the contact")
    finally:
        mm.HISTORY_DIR = None
    print("DM history moves out of the preferences: ok")



def test_uptime_survives_the_ticks_wrap():
    m = _fresh()
    wrap = 1 << 30
    real_diff = time.ticks_diff
    time.ticks_diff = lambda a, b: ((a - b + wrap // 2) % wrap) - wrap // 2
    try:
        ticks = [wrap - 5000]
        m._now_ms = lambda: ticks[0]
        m._up_state = None
        first = m._uptime_s()
        ticks[0] = 3000                      # 8 s later, past the wrap
        _assert(m._uptime_s() == first + 8, (first, m._uptime_s()))
    finally:
        time.ticks_diff = real_diff
    print("uptime past the ticks wrap: ok")



def test_adverts_cannot_rename_without_a_signature():
    import struct
    import mcbadge_advert as ma
    import mcbadge_crypto as mc
    from mcbadge_packet import (MeshCorePacket, make_header, encode_path_len, ROUTE_TYPE_FLOOD,
                                PAYLOAD_TYPE_ADVERT)
    pub, prv = mc.generate_keypair(seed=bytes([21] * 32))

    def advert(ts, name, good=True):
        app = ma.build_advert_appdata(ma.ADV_TYPE_CHAT, name)
        sig = mc.sign(prv, ma.advert_signed_message(pub, ts, app)) if good else bytes(64)
        payload = ma.assemble_advert_payload(pub, ts, sig, app)
        return MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_ADVERT),
                              encode_path_len(0), b"", payload).to_bytes()
    m = _fresh()
    m._spawn = lambda fn, args=(), what="": fn(*args)        # run the check right here
    _assert(m.add_contact(pub.hex(), "amy")[0])
    m._ingest(advert(1796626000, "mallory", good=False), rssi=-60, snr=10)
    _assert(m.get_contact(pub.hex())["name"] == "amy", "a forged advert renamed a contact")
    m._ingest(advert(1796626100, "amy2"), rssi=-60, snr=10)
    _assert(m.get_contact(pub.hex())["name"] == "amy2", "a signed advert renames it")
    m._dup_hashes = [] if hasattr(m, "_dup_hashes") else None
    m._ingest(advert(1796626050, "old name"), rssi=-61, snr=9)  # older than the last one
    _assert(m.get_contact(pub.hex())["name"] == "amy2")
    print("adverts cannot rename without a signature: ok")



def test_bringup_respects_stop_and_redoes_for_new_settings():
    m = _fresh()
    real_sleep = time.sleep
    time.sleep = lambda s: None
    try:
        ups = []
        released = []
        mm.mcbadge_radio.lock_release = lambda who: released.append(who)
        m._bring_up_radio = lambda: ups.append(1) or True
        # stop() during the 1 s wait: nothing is brought up
        m._running = False
        m._bringup_in_progress = True
        m._radio_init_thread()
        _assert(ups == [] and m._bringup_in_progress is False)
        # new settings while a bring-up runs: one more round afterwards
        m._running = True

        def up_and_change():
            ups.append(1)
            if len(ups) == 1:
                m._spawn_radio_init()           # restart() for a new preset, mid bring-up
            return True
        m._bring_up_radio = up_and_change
        m._bringup_in_progress = True
        m._spawn_secret_precompute = lambda: None
        m._radio_init_thread()
        _assert(len(ups) == 2, ups)
        # a failed start keeps the service on, for the watchdog to try again
        m._bring_up_radio = lambda: False
        m._bringup_in_progress = True
        m._radio_init_thread()
        _assert(m._running is True and released, "claim handed back, service still on")
    finally:
        time.sleep = real_sleep
    print("bring-up respects stop and redoes for new settings: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
