"""Desktop CPython tests for the clock that learns the real time from adverts.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_clock.py
"""

import time

import mcbadge_clock as mc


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
    _assert(abs(c.now(131, 131) - (base + 131)) <= 1)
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


def test_micropython_counts_from_2000():
    """On the badge time.time() is seconds since 2000 also when the clock is right (seen on
    2026-12-07: 849942512 with localtime 2026-12-07 07:08:32), and localtime() wants the same."""
    real_time, real_localtime, real_gmtime = time.time, time.localtime, time.gmtime
    unix = 1796627312                                   # 2026-12-07 07:08:32 UTC
    try:
        mc._epoch_offset = None
        time.gmtime = lambda *a: (2000, 1, 1, 0, 0, 0, 5, 1, 0) if a == (0,) else real_gmtime(*a)
        time.time = lambda: unix - mc.UNIX_AT_2000
        time.localtime = lambda t=None: real_gmtime((unix - mc.UNIX_AT_2000 if t is None else t)
                                                    + mc.UNIX_AT_2000)
        _assert(mc.epoch_offset() == mc.UNIX_AT_2000)
        _assert(mc.wall_s() == unix and mc.is_real(mc.wall_s()))
        _assert(mc.local(unix)[:6] == (2026, 12, 7, 7, 8, 32), mc.local(unix))
        _assert(mc.day_number(unix) == 20261207)
        _assert(mc.format_day(unix) == "Today" and mc.format_day(unix - 86400) == "Yesterday")
        c = mc.Clock()
        _assert(c.now(mc.wall_s(), 100) == unix, "a synced clock counts, also from 2000")
        # a badge that does not know the time: about 2000-01-01 plus its uptime
        time.time = lambda: 3600
        _assert(not mc.is_real(mc.wall_s()) and c.now(mc.wall_s(), 100) is None)
    finally:
        time.time, time.localtime, time.gmtime = real_time, real_localtime, real_gmtime
        mc._epoch_offset = None
    _assert(mc.epoch_offset() == 0)
    print("MicroPython's epoch of 2000: ok")


def test_os_time_zone():
    """time.localtime() on the badge is UTC whatever the OS setting; local() applies it."""
    import sys
    import types
    calls = []

    class TZ:
        timezone_preference = "Europe/Brussels"

        @staticmethod
        def refresh_timezone_preference():
            pass

        @staticmethod
        def timezone_to_posix_time_zone(name):
            return "CET-1CEST,M3.5.0,M10.5.0/3"

    summer_start = 1806195600          # 2027-03-28 01:00 UTC

    def tzoffset(t, ptz):
        calls.append(t)
        if t < summer_start:
            return (3600, 0, 0, summer_start)
        return (7200, 1, summer_start, summer_start + 10 ** 7)

    mpos = types.ModuleType("mpos")
    mpos.TimeZone = TZ
    ptz = types.ModuleType("localPTZtime")
    ptz.tzoffset = tzoffset
    saved = {k: sys.modules.get(k) for k in ("mpos", "localPTZtime")}
    sys.modules.update({"mpos": mpos, "localPTZtime": ptz})
    try:
        mc._tz_cache = (None, 0, 0, 0)
        winter = 1796627312                # 2026-12-07 07:08:32 UTC
        _assert(mc.local(winter)[:6] == (2026, 12, 7, 8, 8, 32), mc.local(winter))
        _assert(mc.format_time(winter) == "08:08")
        _assert(mc.local(winter + 60)[4] == 9 and len(calls) == 1, "the offset is cached")
        _assert(mc.local(summer_start)[:5] == (2027, 3, 28, 3, 0), mc.local(summer_start))
        _assert(len(calls) == 2, "a DST change asks again")
        # a late evening in UTC is the next day locally
        _assert(mc.day_number(1796686200) == 20261208)      # 2026-12-07 23:30 UTC
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        mc._tz_cache = (None, 0, 0, 0)
    print("OS time zone: ok")



def test_one_node_alone_does_not_set_the_time():
    c = mc.Clock()
    base = 1796490000
    _assert(not c.observe(base + 100, 100, 100, "aa"))
    _assert(not c.observe(base + 160, 160, 160, "aa"))      # the same node again: not enough
    _assert(c.now(170, 170) is None)
    _assert(c.observe(base + 200, 200, 200, "bb"))          # a second node agrees
    _assert(abs(c.now(210, 210) - (base + 210)) <= 1)
    print("one node alone: ok")


def test_field_clocks_a_minute_apart_agree():
    # badge #2, 2026-12-15: three nodes 49 to 110 s apart never agreed within 5 s
    c = mc.Clock()
    _assert(not c.observe(1797363586 + 500, 500, 500, "99"))
    _assert(c.observe(1797363635 + 600, 600, 600, "72"))
    _assert(abs(c.now(700, 700) - (1797363610 + 700)) <= 1)      # the midpoint of the two
    c.observe(1797363696 + 800, 800, 800, "06")                    # a third: confirms, no jump
    _assert(abs(c.now(900, 900) - (1797363610 + 900)) <= 1 and c.offset_uptime == 800)
    print("field clocks a minute apart: ok")


def test_the_phone_sets_the_time():
    c = mc.Clock()
    _assert(not c.set(5000, 100), "not a real time")
    _assert(c.set(1796490000, 100))
    _assert(c.now(130, 130) == 1796490030)
    print("phone sets the time: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
