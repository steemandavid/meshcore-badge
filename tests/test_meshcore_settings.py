"""Desktop CPython tests for the settings model and the radio presets.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_settings.py

These are the mistakes that are invisible until someone is on a camp with a badge that floods
an advert every minute, has zero send attempts, or sleeps the wrong time after a transmit.
"""

import mcbadge_presets as mp
import mcbadge_settings as ms


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


class FakePrefs:
    """The slice of SharedPreferences that Settings uses."""

    def __init__(self):
        self.data = {}

    def _get(self, key, default):
        # like MicroPythonOS's SharedPreferences: a stored None reads back as the default
        # (that hid "My own values" for the radio behind the preset until 0.9.8)
        v = self.data.get(key)
        return default if v is None else v

    def get_int(self, key, default):
        return self._get(key, default)

    def get_bool(self, key, default):
        return self._get(key, default)

    def get_string(self, key, default):
        return self._get(key, default)

    def get_list(self, key, default):
        return self._get(key, default)

    def get_dict(self, key, default):
        return self._get(key, default)

    def edit(self):
        prefs = self

        class Ed:
            def __getattr__(self, name):
                if not name.startswith("put_"):
                    raise AttributeError(name)
                return lambda k, v: prefs.data.__setitem__(k, v)

            def commit(self):
                return True
        return Ed()


def test_path_hash_mode():
    p = FakePrefs()
    s = ms.Settings(p)
    _assert(s.get("path_hash_mode") == 1, "2-byte hashes unless chosen otherwise")
    _assert(s.set("path_hash_mode", 0) == (True, None))
    _assert(ms.Settings(p).get("path_hash_mode") == 0, "a chosen 1-byte survives the 2-byte default")
    _assert(s.set("path_hash_mode", 2)[0] and not s.set("path_hash_mode", 3)[0])
    _assert(s.get("path_hash_mode") == 2)
    print("  ok: path hash size")


def test_defaults():
    s = ms.Settings(FakePrefs())
    _assert(s.get("dm_attempts") == 4)
    _assert(s.get("auto_advert_h") == 0)
    _assert(s.get("preset") == mp.DEFAULT_PRESET == "EU/UK (Narrow)")
    _assert(s.get("custom_radio") is None)
    _assert(len(s.get("quick_messages")) == 6 and "OK" in s.get("quick_messages"))
    r = s.radio()
    _assert(r == {"freq": 869.618, "sf": 8, "bw": 62.5, "cr": 8, "power": 22}, r)
    print("defaults: ok")


def test_out_of_range_falls_back_and_is_refused():
    p = FakePrefs()
    p.data.update({"dm_attempts": 0, "auto_advert_h": 1, "tx_power": 99, "max_messages": "x"})
    s = ms.Settings(p)
    _assert(s.get("dm_attempts") == 4)            # 0 attempts would strand every DM
    _assert(s.get("auto_advert_h") == 0)          # below the 3-hour floor of NF-6: off
    _assert(s.get("tx_power") == 22)
    _assert(s.get("max_messages") == 200)
    for name, bad in (("dm_attempts", 5), ("dm_attempts", 0), ("retry_after_s", 0),
                      ("auto_advert_h", 2), ("tx_power", 23), ("preset", "Mars"),
                      ("custom_radio", {"freq": 869.618, "sf": 9, "bw": 63, "cr": 5}),
                      ("custom_radio", {"freq": 869.618, "sf": 6, "bw": 62.5, "cr": 5}),
                      ("custom_radio", {"freq": 1200, "sf": 7, "bw": 62.5, "cr": 5}),
                      ("custom_radio", {"freq": 869.618, "sf": 7, "bw": 62.5, "cr": 9}),
                      ("nope", 1)):
        ok, err = s.set(name, bad)
        _assert(not ok, "%r accepted %r" % (name, bad))
    _assert("nope" not in p.data)
    print("validation: ok")


def test_store_quirks_fall_back_to_defaults():
    # MicroPythonOS's SharedPreferences hands back {} for a missing dict, and ints stored in
    # a string; neither may make a setting unusable
    p = FakePrefs()
    p.data.update({"custom_radio": {}, "dm_attempts": "3", "quick_messages": "nope",
                   "preset": 5, "led_notify": 1})
    p.get_dict = lambda k, d: {}
    s = ms.Settings(p)
    _assert(s.get("custom_radio") is None)
    _assert(s.get("dm_attempts") == 3)
    _assert(s.get("quick_messages") == ms.DEFAULT_QUICK_MESSAGES)
    _assert(s.get("preset") == mp.DEFAULT_PRESET and s.get("led_notify") is True)
    _assert(s.radio()["freq"] == 869.618)
    ok, _ = s.set("custom_radio", {})
    _assert(ok and s.get("custom_radio") is None)
    print("store quirks: ok")


def test_set_and_roundtrip():
    p = FakePrefs()
    s = ms.Settings(p)
    for name, value in (("dm_attempts", 2), ("retry_after_s", 20), ("auto_advert_h", 4),
                        ("tx_power", 14), ("led_notify", False), ("max_messages", 50),
                        ("preset", "Netherlands"),
                        ("custom_radio", {"freq": 869.525, "sf": 9, "bw": 125.0, "cr": 5})):
        ok, err = s.set(name, value)
        _assert(ok, "%s: %s" % (name, err))
        _assert(s.get(name) == value, name)
    # a valid custom configuration only applies once the preset is switched off
    _assert(s.radio()["freq"] == 869.618 and s.radio()["sf"] == 7, s.radio())
    ok, _ = s.set("preset", None)
    _assert(ok and s.get("preset") is None)
    r = s.radio()
    _assert(r == {"freq": 869.525, "sf": 9, "bw": 125.0, "cr": 5, "power": 14}, r)
    # an older custom configuration carried a power: "Transmit power" still rules
    _assert(s.set("custom_radio", dict(r, power=22))[0] and s.set("tx_power", 10)[0])
    _assert(s.radio()["power"] == 10, s.radio())
    print("roundtrip: ok")


def test_quick_messages_are_tidied():
    out = ms.clean_quick_messages(["  OK  ", "", "OK", "  Yes ", None, 5, "x" * 400])
    _assert(out == ["OK", "Yes", "x" * ms.MAX_QUICK_LEN], out)
    _assert(ms.clean_quick_messages([]) == [], "an empty list is a valid choice")
    _assert(ms.clean_quick_messages(None, ["OK"]) == ["OK"])
    _assert(len(ms.clean_quick_messages([str(i) for i in range(40)])) == ms.MAX_QUICK_MESSAGES)
    print("quick messages: ok")


def test_presets_match_the_published_list():
    titles = mp.preset_titles()
    _assert(len(titles) == 27 and len(set(titles)) == 27, titles)
    for title, freq, sf, bw, cr, _ in mp.PRESETS:
        ok, err = mp.check_radio({"freq": freq, "sf": sf, "bw": bw, "cr": cr})
        _assert(ok, "%s: %s" % (title, err))
    _assert(mp.describe(mp.preset_radio("EU/UK (Narrow)")) == "869.618MHz / SF8 / BW62.5 / CR8")
    _assert(mp.preset_radio("no such preset") == mp.preset_radio(mp.DEFAULT_PRESET))
    kw = mp.radio_kwargs({"freq": 869.618, "sf": 8, "bw": 62.5, "cr": 8, "power": 22})
    _assert(kw["freq"] == 869.618 and kw["cr"] == 8 and kw["power"] == 22 and kw["bw"] == 62.5)
    try:
        mp.radio_kwargs({"freq": 869.618, "sf": 8, "bw": 62.5, "cr": 9})
        _assert(False, "invalid radio accepted")
    except ValueError:
        pass
    print("presets: ok")


def test_time_on_air():
    def old(pl):                 # the fixed SF8 / BW62.5 / CR8 formula the app shipped with
        t_sym = (1 << 8) / 62500.0
        t_pre = (16 + 4.25) * t_sym
        num = 8 * pl - 32 + 28 + 16
        den = 4 * (8 - 2 * 0)
        n = 8 + max((((num + den - 1) // den) * (4 + 4)), 0)
        return int((t_pre + n * t_sym) * 1000)
    for pl in (0, 1, 20, 52, 100, 184):
        _assert(mp.time_on_air_ms(pl, 8, 62.5, 8) == old(pl), pl)
    # Semtech AN1200.13 shape: 8 symbols of overhead, more bytes cost whole blocks
    _assert(mp.time_on_air_ms(1, 8, 62.5, 8) < mp.time_on_air_ms(184, 8, 62.5, 8))
    # by hand, SF8 / BW62.5 (4.096 ms a symbol), 52 bytes, CRC, explicit header, 4/8:
    # 20.25 preamble symbols + 8 + ceil(428/32)=14 blocks x 8 symbols = 120 symbols
    _assert(mp.time_on_air_ms(52, 8, 62.5, 8) == int((20.25 * 0.004096 + 120 * 0.004096) * 1000))
    _assert(mp.time_on_air_ms(52, 8, 62.5, 8) > mp.time_on_air_ms(52, 8, 62.5, 7))   # 4/8 is longer
    # slower modulations take longer, and the deprecated presets much longer
    fast = mp.time_on_air_ms(52, 8, 62.5, 8)
    _assert(mp.time_on_air_ms(52, 7, 62.5, 5) < fast)
    _assert(mp.time_on_air_ms(52, 11, 250.0, 5) > fast)         # EU/UK (Deprecated)
    _assert(mp.time_on_air_ms(52, 12, 62.5, 5) > fast * 8)        # LDRO territory
    _assert(mp.time_on_air_ms(52, 11, 62.5, 5) > mp.time_on_air_ms(52, 11, 250.0, 5))
    # LDRO kicks in past 16 ms per symbol: SF11 on 62.5 kHz (32.8 ms) yes, SF10 (16.4 ms) yes,
    # SF9 on 62.5 kHz (8.2 ms) no. Without LDRO the slow ones would be computed too short.
    def no_ldro(pl, sf, bw, cr):
        return mp.time_on_air_ms(pl, sf, bw, cr, preamble=16) if sf <= 8 else None
    ldro = mp.time_on_air_ms(52, 11, 62.5, 5)
    t_sym, de = 2048 / 62500.0, 1
    n = 8 + ((416 + 36 - 1) // 36) * 5          # 12 blocks of 5 symbols, plus the 8 of overhead
    _assert(abs(ldro - (20.25 * t_sym + n * t_sym) * 1000) < 1, (ldro, n))
    print("time on air: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
