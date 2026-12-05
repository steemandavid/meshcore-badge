"""Desktop CPython tests for the clock that learns the real time from adverts.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_clock.py
"""

import time

import meshcore_clock as mc


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_is_real():
    _assert(not mc.is_real(None) and not mc.is_real(19545) and not mc.is_real(0))
    _assert(mc.is_real(1796498058))
    _assert(mc.format_time(19545) == "" and mc.format_day(19545) == "")
    t = time.mktime((2026, 12, 5, 14, 7, 0, 0, 0, -1))
    _assert(mc.format_time(t) == "14:07" and mc.format_time(t, True) == "14:07:00")
    _assert(mc.day_number(t) == 20261205)
    print("is real: ok")


def test_offset_needs_two_adverts_that_agree():
    c = mc.Clock()
    base = 1796490000                      # real time when the badge came up (uptime 0)
    _assert(c.now(20000, 20000) is None)
    _assert(not c.observe(20000 + 5, 20000, 20000))          # the other node's clock is unset too
    _assert(not c.observe(base + 120, 120, 120))             # a real one, but only once
    _assert(c.now(120, 120) is None, "one advert is not proof")
    _assert(not c.observe(base + 130 + 600, 130, 130))       # a node whose clock is 10 min off
    _assert(c.now(130, 130) is None)
    _assert(c.observe(base + 131, 131, 131))                 # a second node agrees with the first
    _assert(c.now(131, 131) == base + 131)
    _assert(abs(c.now(5000, 5000) - (base + 5000)) <= 1)
    print("offset from adverts: ok")


def test_synced_os_clock_wins():
    c = mc.Clock()
    base = 1796490000
    c.observe(base + 100, 100, 100)
    c.observe(base + 101, 101, 101)
    synced = 1796499999
    _assert(c.now(synced, 999) == synced, "the OS knows better than we do")
    _assert(not c.observe(base - 86400, 1000, synced))       # nothing to learn from adverts now
    print("synced OS clock: ok")


def test_offset_expires_and_resets():
    c = mc.Clock()
    base = 1796490000
    _assert(not c.observe(base + 10, 10, 10))
    _assert(c.observe(base + 12, 12, 12))
    # a new agreeing advert refreshes it, so it stays trusted
    c.observe(base + 12 + 2 * 86400, 12 + 2 * 86400, 12 + 2 * 86400)
    _assert(c.now(12 + 2 * 86400 + 100, 12 + 2 * 86400 + 100) is not None)
    # not confirmed for three days: not trusted any more
    _assert(c.now(0, 12 + 2 * 86400 + 100 + 3 * 86400) is None)
    # a reboot: the uptime starts again, so the old offset is forgotten rather than believed
    c = mc.Clock()
    c.observe(base + 10, 10, 10)
    c.observe(base + 12, 12, 12)
    _assert(c.now(0, 5) is None and c.offset_s is None)
    # and it is learned again from the mesh, now with the new uptime
    real = base + 5 * 86400                   # five days later
    _assert(not c.observe(real + 6, 6, 6))                 # once: not yet
    _assert(not c.observe(real + 99 - 3600, 99, 99))       # a node whose clock is an hour off
    _assert(c.now(0, 99) is None)
    _assert(c.observe(real + 7, 7, 7))                     # a second one agrees with the first
    _assert(abs(c.now(0, 60) - (real + 60)) <= 1, c.now(0, 60))
    _assert(not c.observe(real + 200 + 7200, 200, 200))    # an outlier does not move it
    _assert(abs(c.now(0, 200) - (real + 200)) <= 1)
    print("offset expiry and reboot: ok")


def test_day_lines():
    now = time.mktime((2026, 12, 5, 9, 0, 0, 0, 0, -1))
    _assert(mc.format_day(now, now) == "Today")
    _assert(mc.format_day(now - 86400, now) == "Yesterday")
    _assert(mc.format_day(time.mktime((2026, 11, 28, 23, 30, 0, 0, 0, -1)), now) == "2026-11-28")
    print("day lines: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
