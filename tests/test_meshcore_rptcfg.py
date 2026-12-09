"""Desktop CPython tests for repeater configuration commands (mcbadge_rptcfg).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_rptcfg.py

The firmware matches commands by their first letters and truncates strings silently, so the
point of these tests is what is REFUSED as much as what is built.
"""

import mcbadge_rptcfg as rc


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


OWN = "ab" * 32


def test_every_setting_builds_and_passes_the_gate():
    samples = {"name": "bench test", "lat": "51.05", "lon": "3.72", "owner.info": "David|ON4BDS",
               "guest.password": "guest1", "allow.read.only": "off", "tx": "5", "af": "1.5",
               "rxdelay": "0", "txdelay": "0.5", "direct.txdelay": "0.2", "int.thresh": "14",
               "cad": "on", "radio.rxgain": "off", "agc.reset.interval": "60", "multi.acks": "1",
               "path.hash.mode": "1", "repeat": "on", "flood.max": "8", "flood.max.unscoped": "4",
               "flood.max.advert": "8", "loop.detect": "moderate", "advert.interval": "0",
               "flood.advert.interval": "12"}
    for s in rc.SETTINGS:
        key = s[1]
        _assert(key in samples, "no sample for " + key)
        cmd, err = rc.set_command(key, samples[key])
        _assert(err is None, "%s: %s" % (key, err))
        _assert(rc.check_command(cmd) is None, cmd)
        _assert(rc.check_command(rc.get_command(key)) is None, key)
    _assert(rc.set_command("lat", " 51.050000 ")[0] == "set lat 51.05")
    _assert(rc.set_command("repeat", "OFF")[0] == "set repeat off")


def test_values_outside_the_firmware_limits_are_refused():
    bad = [("name", ""), ("name", "a" * 32), ("name", "a,b"), ("name", "a|b"), ("name", "x\ny"),
           ("lat", "91"), ("lon", "abc"), ("tx", "23"), ("tx", "1.5"), ("af", "10"),
           ("txdelay", "2.5"), ("flood.max", "65"), ("advert.interval", "30"),
           ("advert.interval", "241"), ("flood.advert.interval", "2"), ("repeat", "yes"),
           ("loop.detect", "aggressive"), ("path.hash.mode", "3"), ("guest.password", ""),
           ("guest.password", "x" * 16), ("guest.password", " lead"), ("owner.info", "o" * 120),
           ("owner.info", ""), ("nope", "1")]
    for key, val in bad:
        cmd, err = rc.set_command(key, val)
        _assert(cmd is None and err, "%s=%r passed" % (key, val))


def test_admin_password_entered_twice_and_never_truncated():
    _assert(rc.check_password("s3cret", "s3cret") == ("password s3cret", None))
    _assert(rc.check_password("s3cret", "s3creT")[0] is None)
    _assert(rc.check_password("", "")[0] is None)
    _assert(rc.check_password("a" * 16, "a" * 16)[0] is None)      # firmware keeps 15
    _assert(rc.check_password("a b", "a b")[0] is None)
    _assert(rc.check_command("password " + "a" * 15) is None)
    _assert(rc.check_command("password " + "a" * 16) is not None)


def test_radio_commands():
    _assert(rc.radio_command("869.618", "62.5", "8", "8") == ("set radio 869.618,62.5,8,8", None))
    _assert(rc.radio_command("869.45", "62.50", "8", "8")[0] is None)      # not a chip bandwidth
    _assert(rc.radio_command("869.45", "62.5", "4", "8")[0] is None)
    _assert(rc.radio_command("869.45", "62.5", "8", "9")[0] is None)
    _assert(rc.tempradio_command("869.45", "62.5", "8", "8", "10")[0] == "tempradio 869.45,62.5,8,8,10")
    _assert(rc.tempradio_command("869.45", "62.5", "8", "8", "0")[0] is None)
    _assert(rc.check_command("set radio 869.618,62.5,8,8") is None)
    _assert(rc.check_command("tempradio 869.45,62.5,8,8,10") is None)
    _assert(rc.check_command("set radio 869.618,62.5,8") is not None)
    _assert(rc.parse_radio("869.4500122,62.5,8,8") == ("869.45", "62.5", "8", "8"))
    _assert(rc.parse_radio("869.618,62.500,8,8")[1] == "62.5")
    _assert(rc.parse_radio("junk") is None)


def test_the_gate_refuses_dangerous_and_typed_commands():
    for cmd in ("poweroff", "shutdown", "powerofff", "start ota", "set prv.key " + "00" * 64,
                "clkreboot", "time 1800000000", "erase", "set freq 869.5", "get acl",
                "get prv.key", "log start", "gps on", "sensor set x 1", "set bridge.enabled on",
                "set adc.multiplier 2", "rebootx", "reboot now", "advertise", "set name a,b",
                "set name", "set tx 99", "ver ", " ver", "12|ver", "ver\nreboot",
                "region put * x", "setperm abcd 3", "setperm " + OWN + " 1",
                "neighbor.remove xyz", ""):
        _assert(rc.check_command(cmd, own_pubkey_hex=OWN) is not None, "passed: %r" % cmd)
    for cmd in ("ver", "board", "clock", "neighbors", "get radio", "reboot", "advert",
                "advert.zerohop", "clock sync", "clear stats", "discover.neighbors",
                "powersaving on", "region", "region save", "region put be", "region put gent be",
                "region home be", "region allowf be", "setperm " + "cd" * 32 + " 1",
                "neighbor.remove 72b5ba"):
        _assert(rc.check_command(cmd, own_pubkey_hex=OWN) is None, "refused: %r" % cmd)


def test_setperm_needs_the_full_key_and_spares_your_own_admin():
    _assert(rc.setperm_command("72b5ba", 1)[0] is None)
    _assert(rc.setperm_command("CD" * 32, 2)[0] == "setperm " + "cd" * 32 + " 2")
    _assert(rc.setperm_command(OWN, 0, OWN)[0] is None)
    _assert(rc.setperm_command(OWN, 3, OWN)[0] == "setperm %s 3" % OWN)
    _assert(rc.setperm_command("cd" * 32, 4)[0] is None)


def test_tags_and_replies():
    _assert(rc.tag_command(7, "ver") == "07|ver")
    _assert(rc.tag_command(123, "get tx") == "23|get tx")
    _assert(rc.split_reply("07|> 869.4500122,62.5,8,8") == (7, "869.4500122,62.5,8,8"))
    _assert(rc.split_reply("23|OK") == (23, "OK"))
    _assert(rc.split_reply("-> v1.18.0 (Build: 15 Oct 2026)") == (None, "v1.18.0 (Build: 15 Oct 2026)"))
    _assert(rc.split_reply("> ") == (None, ""))
    _assert(rc.split_reply("ab|x") == (None, "ab|x"))


def test_risk_levels():
    _assert(rc.risk_of("password x") == rc.RISK_ACCESS)
    _assert(rc.risk_of("set guest.password x") == rc.RISK_ACCESS)
    _assert(rc.risk_of("set radio 869.618,62.5,8,8") == rc.RISK_REBOOT)
    _assert(rc.risk_of("reboot") == rc.RISK_REBOOT)
    _assert(rc.risk_of("set repeat off") == rc.RISK_SERVICE)
    _assert(rc.risk_of("set name x") == rc.RISK_NONE)
    _assert(rc.risk_of("advert") == rc.RISK_NONE)


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
