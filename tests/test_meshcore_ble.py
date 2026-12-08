"""Desktop tests for the BLE bond store of the phone link (F-CP-1): no radio needed.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_ble.py
"""

import mcbadge_ble as b


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


class _Store:
    def __init__(self):
        self.d = {}

    def load(self, name, default):
        return self.d.get(name, default)

    def save(self, name, value):
        self.d[name] = value


def _transport(store):
    t = b.BleTransport.__new__(b.BleTransport)       # no bluetooth on the desktop
    t.store, t._secrets, t._order, t._bonds_dirty = store, {}, [], False
    return t


def test_bonds_are_evicted_oldest_first():
    t = _transport(_Store())
    for i in range(b.MAX_BONDS * 4 + 8):
        t._set_secret(1 + i % 2, bytes([i]), b"v%d" % i)
    _assert(len(t._secrets) == b.MAX_BONDS * 4)
    _assert((1, bytes([0])) not in t._secrets and (1, bytes([8])) in t._secrets, t._order[:3])
    t._set_secret(1, bytes([8]), b"again")         # used again: now the newest
    _assert(t._order[-1] == (1, bytes([8])))
    _assert(t._get_secret(1, 0, None) == b"v10", "by index, oldest first")
    _assert(t._get_secret(2, 0, bytes([9])) is None, "peer keys by address: never (#20083)")
    _assert(t._get_secret(1, 0, bytes([8])) == b"again")
    print("bonds evicted oldest first: ok")


def test_bond_order_survives_a_restart():
    store = _Store()
    t = _transport(store)
    for i in range(5):
        t._set_secret(1, bytes([i]), b"v")
    t._set_secret(1, bytes([0]), b"newest")
    t._save_bonds()
    t2 = _transport(store)
    t2._load_bonds()
    _assert(t2._order == t._order and t2._secrets[(1, bytes([0]))] == b"newest")
    print("bond order survives a restart: ok")



def test_a_write_just_before_the_pairing_is_kept():
    class _Ble:
        value = b""
        def gatts_read(self, h):
            return self.value
    class _Comp:
        def __init__(self):
            self.got, self.connected = [], None
        def feed(self, f):
            self.got.append(f)
        def set_connected(self, on):
            self.connected = on
    t = _transport(_Store())
    t.ble, t.c, t.rx = _Ble(), _Comp(), 7
    t.refused, t._early, t._note, t._advertise = 0, [], (lambda *a: None), (lambda: None)
    b._ticks = lambda: 0                              # no ticks_ms on the desktop
    t._irq(b._IRQ_CENTRAL_CONNECT, (1, 0, b"x"))
    t.ble.value = b"\x01app"
    t._irq(b._IRQ_GATTS_WRITE, (1, 7))                 # before ENCRYPTION_UPDATE
    _assert(t.c.got == [] and t.refused == 0)
    t._irq(b._IRQ_ENCRYPTION_UPDATE, (1, True, True, True, 16))
    _assert(t.c.got == [b"\x01app"] and t.c.connected, t.c.got)
    # never confirmed: dropped and counted
    t._irq(b._IRQ_CENTRAL_DISCONNECT, (1, 0, b"x"))
    t._irq(b._IRQ_CENTRAL_CONNECT, (1, 0, b"x"))
    t._irq(b._IRQ_GATTS_WRITE, (1, 7))
    t._irq(b._IRQ_CENTRAL_DISCONNECT, (1, 0, b"x"))
    _assert(t.c.got == [b"\x01app"] and t.refused == 1, (t.c.got, t.refused))
    print("a write just before the pairing is kept: ok")



def _desktop_aes(key, block):
    try:
        from Crypto.Cipher import AES
        return AES.new(key, AES.MODE_ECB).encrypt(block)
    except ImportError:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        return e.update(block) + e.finalize()


def test_android_private_address_finds_its_bond():
    # the real bond of David's phone (identity F8:0F:F9:EA:88:57) and the random address it
    # reconnected from on 2026-12-08, 43:61:FF:23:90:83, which MicroPython did not resolve
    ident = bytes.fromhex("005788eaf90ff8")
    peer = bytes.fromhex("005788eaf90ff800000010000000000000000000000000007c6a027b8e5e5e8b28875223cf92945801a65ed8eda13553100f14dae89f7423ae011edfb99cb873d7d15fbebb1b7e6f7ec50100000000000300000000000000")
    ours = b"our keys for the phone"
    t = _transport(_Store())
    t._aes = _desktop_aes
    t._set_secret(b._SECRET_PEER, ident, peer)
    t._set_secret(1, ident, ours)
    rpa_key = bytes([1]) + bytes.fromhex("4361ff239083")[::-1]
    _assert(t._get_secret(1, 0, rpa_key) == ours, "resolved to the bond")
    _assert(t._get_secret(1, 0, bytes([1]) + bytes.fromhex("4361ff239084")[::-1]) is None,
            "another address: no keys")
    _assert(t._get_secret(b._SECRET_PEER, 0, rpa_key) is None, "peer keys by address: never")
    print("Android's private address finds its bond: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
