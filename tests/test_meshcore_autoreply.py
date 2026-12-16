"""Desktop CPython tests for the automatic answer to test messages (setting "test_reply").

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_autoreply.py
"""

import mcbadge_autoreply as ar
import mcbadge_manager
from mcbadge_manager import MeshCoreManager as M, reset_desktop_prefs
from mcbadge_channel import PUBLIC_CHANNEL, Channel, encode_group_text

TEST_CH = Channel.from_hashtag_name("test")
from mcbadge_packet import (MeshCorePacket, make_header, encode_path_len, ROUTE_TYPE_FLOOD,
                            PAYLOAD_TYPE_GRP_TXT)


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_is_test():
    for t in ("test", "Test 123", "TEST", "#test", "test!", "a test from Gent", "test1",
              "testing... no, test", "(test)", "ping/test", "@[Bob] test please"):
        _assert(ar.is_test(t), t)
    for t in ("", None, "testing", "contest", "attest", "tests", "hello", "t e s t", "tést",
              "@[Test] received in Gent: 1 hop, path 2f", "@[test node] ok"):
        _assert(not ar.is_test(t), t)
    print("is_test: ok")


def test_format_path():
    _assert(ar.format_path(b"\x2f\x5b\x33", 1) == "2f,5b,33")
    _assert(ar.format_path(b"\x2f\x4a\x5b\x11", 2) == "2f4a,5b11")
    _assert(ar.format_path(b"", 1) == "")
    print("format_path: ok")


def test_build_reply():
    r = ar.build_reply("ack Dendermonde", 7, b"\x2f\x5b\x33\x01\x02\x03\x04", 1, snr=7.5,
                       mention="Bob")
    _assert(r == "@[Bob] ack Dendermonde 7 hops 2f,5b,33,01,02,03,04", r)
    r = ar.build_reply("", 1, b"\x2f\x4a", 2, snr=-3.0, mention="Bob")
    _assert(r == "@[Bob] ack 1 hop 2f4a", r)
    r = ar.build_reply("ack Dendermonde", 0, b"", 1, snr=10.25)
    _assert(r == "ack Dendermonde 0 hops direct", r)
    r = ar.build_reply("x", 0, b"", 1, direct=True)
    _assert(r == "x direct route", r)
    # too long: the path is cut first, ending in "..."
    path = bytes(range(0x10, 0x10 + 40))
    r = ar.build_reply("ack Dendermonde", 40, path, 1, snr=5, room=60)
    _assert(len(r) <= 60 and r.startswith("ack Dendermonde 40 hops 10,11,")
            and r.endswith(",..."), r)
    r = ar.build_reply("ack Dendermonde", 40, path, 1, snr=5, room=20)
    _assert(len(r) <= 20, r)
    print("build_reply: ok")


def test_clean_text():
    _assert(ar.clean_text("  ack\n   Dendermonde ") == "ack Dendermonde")
    _assert(len(ar.clean_text("x" * 100)) == ar.MAX_TEXT)
    _assert(ar.clean_text(None) == "")
    print("clean_text: ok")


def _fresh():
    reset_desktop_prefs()
    M._instance = None
    m = M.get_instance()
    m._tx_queue = []
    if m.get_channel("#test") is None:
        m.add_channel("#test")
    return m


def _incoming(text, sender="Bob", path=b"\x2f\x5b", ts=1000, channel=TEST_CH):
    payload = encode_group_text(channel, sender, text, ts)
    return MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_GRP_TXT),
                          encode_path_len(len(path)), path, payload).to_bytes()


def _flush(m):
    """Make every waiting answer due and let the worker's idle step send it."""
    for i, item in enumerate(m._auto_replies):
        m._auto_replies[i] = (m._now_ms() - 1,) + item[1:]
    m._auto_reply_sent_ms = None
    while m._auto_replies:
        m._auto_reply_tick()
        m._auto_reply_sent_ms = None


def test_off_by_default():
    m = _fresh()
    _assert(m.get_setting("test_reply") is False)
    m._ingest(_incoming("test"), rssi=-80, snr=6.0)
    _assert(not m._auto_replies and not m._tx_queue)
    print("off by default: ok")


def test_channel_answer():
    m = _fresh()
    _assert(m.set_setting("test_reply", True)[0])
    _assert(m.set_setting("test_reply_text", " ack  Dendermonde ")[0])
    _assert(m.get_setting("test_reply_text") == "ack Dendermonde")
    m._ingest(_incoming("hello"), rssi=-80, snr=6.0)
    _assert(not m._auto_replies)
    m._ingest(_incoming("Test from Gent", ts=1010), rssi=-80, snr=6.5)
    _assert(len(m._auto_replies) == 1, m._auto_replies)
    due, kind, chat, reply, who = m._auto_replies[0]
    _assert(kind == "ch" and chat == "#test", (kind, chat))
    _assert(reply == "@[Bob] ack Dendermonde 2 hops 2f,5b", reply)
    # not due yet: nothing goes out
    m._auto_reply_tick()
    _assert(len(m._auto_replies) == 1 and not m._tx_queue)
    _flush(m)
    _assert(len(m._tx_queue) == 1)
    mine = m.get_messages("#test")[-1]
    _assert(not mine["incoming"] and mine["text"] == reply, mine)
    # the same sender again within the minute: no second answer
    m._ingest(_incoming("test again", ts=1100), rssi=-80, snr=6.0)
    _assert(not m._auto_replies)
    # someone else: answered
    m._ingest(_incoming("test", sender="Alice", path=b"", ts=1110), rssi=-60, snr=9.0)
    _assert(m._auto_replies[-1][3] == "@[Alice] ack Dendermonde 0 hops direct", m._auto_replies)
    print("channel answer: ok")


def test_only_on_test_channel():
    m = _fresh()
    m.set_setting("test_reply", True)
    m._ingest(_incoming("test", channel=PUBLIC_CHANNEL), rssi=-80, snr=6.0)
    _assert(not m._auto_replies, m._auto_replies)
    m._ingest(_incoming("test", ts=1500), rssi=-80, snr=6.0)
    _assert(len(m._auto_replies) == 1)
    _assert(ar.answers_on("#test") and ar.answers_on("#Test"))
    _assert(not ar.answers_on("Public") and not ar.answers_on("#testing"))
    print("only on #test: ok")


def test_test_channel_seeded_once():
    reset_desktop_prefs()
    mcbadge_manager._FALLBACK_PREFS.data["test_channel_seeded"] = False   # a badge from before 0.9.11
    M._instance = None
    m = M.get_instance()
    _assert(m.get_channel("#test") is not None)
    m.remove_channel("#test")
    M._instance = None
    m = M.get_instance()
    _assert(m.get_channel("#test") is None)                 # stays deleted
    print("#test seeded once: ok")


def test_muted_and_switched_off():
    m = _fresh()
    m.set_setting("test_reply", True)
    m.set_muted("#test", True)
    m._ingest(_incoming("test"), rssi=-80, snr=6.0)
    _assert(not m._auto_replies)
    m.set_muted("#test", False)
    m._ingest(_incoming("test", ts=2000), rssi=-80, snr=6.0)
    _assert(len(m._auto_replies) == 1)
    m.set_setting("test_reply", False)          # switched off while it waits: not sent
    _flush(m)
    _assert(not m._tx_queue)
    print("muted and switched off: ok")


def test_pending_cap():
    m = _fresh()
    m.set_setting("test_reply", True)
    for i in range(ar.MAX_PENDING + 2):
        m._ingest(_incoming("test", sender="n%d" % i, ts=3000 + 10 * i), rssi=-80, snr=1.0)
    _assert(len(m._auto_replies) == ar.MAX_PENDING)
    print("pending cap: ok")


def test_dm_answer():
    m = _fresh()
    m.set_setting("test_reply", True)
    m.set_setting("test_reply_text", "ack Dendermonde")
    sent = []
    m.send_dm = lambda pub, text: sent.append((pub, text)) or (True, None)
    pkt = MeshCorePacket.parse(_incoming("x", path=b"\x2f\x4a\x5b\x11"))
    pkt = MeshCorePacket(pkt.header, encode_path_len(2, 2), b"\x2f\x4a\x5b\x11", pkt.payload)
    pkt.snr = 4.25
    _assert(m._maybe_auto_reply("dm", "ab" * 32, "Bob", "test", pkt))
    _flush(m)
    _assert(len(sent) == 1 and sent[0][0] == "ab" * 32, sent)
    _assert(sent[0][1] == "ack Dendermonde 2 hops 2f4a,5b11", sent)
    print("dm answer: ok")


def test_delay_slots():
    _assert(ar.reply_delay_ms(0, 0) == ar.DELAY_MIN_MS)
    _assert(ar.reply_delay_ms(0xd7, 255) == ar.DELAY_MIN_MS + (0xd7 % ar.SLOTS) * ar.SLOT_MS
            + ar.JITTER_MS)
    # badges in different slots are at least a slot minus the jitter apart
    a, b = ar.reply_delay_ms(1, 255), ar.reply_delay_ms(2, 0)
    _assert(b - a >= ar.SLOT_MS - ar.JITTER_MS, (a, b))
    _assert(ar.reply_delay_ms(4, 0, dm=True) == ar.DM_DELAY_MS)
    _assert(ar.reply_delay_ms(None, 0) == ar.DELAY_MIN_MS)
    print("delay slots: ok")


def test_answered_by_team():
    t = "ack Dendermonde"
    _assert(ar.answered_by_team("@[Bob] ack Dendermonde 2 hops 2f,5b", t) == "Bob")
    _assert(ar.answered_by_team("@[Bob Smith] ack Dendermonde 0 hops direct", t) == "Bob Smith")
    _assert(ar.answered_by_team("@[Bob] ack Dendermonde direct route", t) == "Bob")
    _assert(ar.answered_by_team("@[Bob] ack Gent 2 hops", t) is None)
    _assert(ar.answered_by_team("@[Bob] ack Dendermonde-Oost 2 hops", t) is None)
    _assert(ar.answered_by_team("@[Bob] ack Dendermonde", t) is None)
    _assert(ar.answered_by_team("ack Dendermonde 2 hops", t) is None)
    _assert(ar.answered_by_team("@[Bob] ack 1 hop 2f", "") == "Bob")
    _assert(ar.answered_by_team("@[] ack 1 hop", "") is None)
    print("answered by team: ok")


def test_team_mate_answers_first():
    m = _fresh()
    m.set_setting("test_reply", True)
    m.set_setting("test_reply_text", "ack Dendermonde")
    m._ingest(_incoming("test", sender="Bob", ts=5000), rssi=-80, snr=6.0)
    m._ingest(_incoming("test", sender="Alice", ts=5001), rssi=-80, snr=6.0)
    _assert(len(m._auto_replies) == 2)
    # another town's answer does not stop ours
    m._ingest(_incoming("@[Bob] ack Gent 1 hop 33", sender="gent_badge", ts=5005),
              rssi=-80, snr=6.0)
    _assert(len(m._auto_replies) == 2)
    # a team mate answered Bob: our answer to Bob is dropped, the one to Alice stays
    m._ingest(_incoming("@[Bob] ack Dendermonde 2 hops 2f,5b",
                        sender="badge_3bab", ts=5006), rssi=-80, snr=6.0)
    _assert([r[4] for r in m._auto_replies] == ["Alice"], m._auto_replies)
    # Bob's test reaching us again later (other route, new message): not answered either
    m._ingest(_incoming("test 2", sender="Bob", ts=5100), rssi=-80, snr=6.0)
    _assert([r[4] for r in m._auto_replies] == ["Alice"], m._auto_replies)
    _flush(m)
    _assert(len(m._tx_queue) == 1)
    _assert(m.get_messages("#test")[-1]["text"].startswith("@[Alice] "))
    print("team mate answers first: ok")


def test_due_answer_not_stuck_behind_later_one():
    m = _fresh()
    m.set_setting("test_reply", True)
    m._auto_replies = [(m._now_ms() + 60000, "ch", "#test", "later", "A"),
                       (m._now_ms() - 1, "ch", "#test", "@[B] received: now", "B")]
    m._auto_reply_tick()
    _assert([r[3] for r in m._auto_replies] == ["later"], m._auto_replies)
    _assert(m.get_messages("#test")[-1]["text"] == "@[B] received: now")
    print("due answer first: ok")


def test_settings_check():
    m = _fresh()
    _assert(m.check_setting("test_reply_text", 5))
    _assert(m.check_setting("test_reply_text", "received in Dendermonde") is None)
    _assert(m.get_setting("test_reply_text") == "")
    print("settings check: ok")


if __name__ == "__main__":
    _ = mcbadge_manager
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
