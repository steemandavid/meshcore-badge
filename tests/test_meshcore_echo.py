"""Desktop CPython tests for counting the repeats of our own channel messages (F-CH-6).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_echo.py
"""

from mcbadge_manager import MeshCoreManager as M
from mcbadge_packet import MeshCorePacket, encode_path_len


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def _echo(raw, path):
    pkt = MeshCorePacket.parse(raw)
    return MeshCorePacket(pkt.header, encode_path_len(len(path)), path, pkt.payload).to_bytes()


def test_count_repeats():
    M._instance = None
    m = M.get_instance()
    m._tx_queue = []
    _assert(m.send_group_text("Public", "hello mesh"))
    raw = m._tx_queue[-1][0]
    msg = m.get_messages("Public")[-1]
    _assert(not msg.get("echoes"))
    m._ingest(_echo(raw, b"\x72"), rssi=-60, snr=10.0)
    _assert(msg["confirmed"] and msg["echoes"] == 1 and msg["echo_via"] == ["72"], msg)
    m._ingest(_echo(raw, b"\x72"), rssi=-60, snr=10.0)            # the same copy again
    _assert(msg["echoes"] == 1)
    m._ingest(_echo(raw, b"\x72\x84"), rssi=-70, snr=5.0)         # further along the same way
    m._ingest(_echo(raw, b"\xaa"), rssi=-90, snr=-3.0)            # another repeater heard us
    _assert(msg["echoes"] == 3 and msg["echo_via"] == ["72", "aa"], msg)
    _assert("Public" in m._dirty_channels)
    print("count repeats: ok")


def test_old_messages_are_forgotten():
    M._instance = None
    m = M.get_instance()
    for i in range(M.MAX_OWN_ECHO + 4):
        m._tx_queue = []
        _assert(m.send_group_text("Public", "msg %d" % i))
    _assert(len(m._own_ch) == M.MAX_OWN_ECHO)
    print("bounded: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
