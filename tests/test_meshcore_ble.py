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


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
