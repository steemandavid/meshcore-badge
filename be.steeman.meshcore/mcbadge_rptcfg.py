"""Repeater configuration over the air: the settings and actions of a MeshCore repeater's CLI.

Pure Python, unit-testable off-badge. Built against the v1.18.0 firmware source
(src/helpers/CommonCLI.cpp, CommonRadioPrefs.cpp, examples/simple_repeater/MyMesh.cpp).

Why a table and not a text field: the firmware matches commands by their FIRST letters
("rebootx" reboots, "poweroffice" powers the node off until someone climbs the mast), and
it truncates strings to its buffers without a word (a 20-character admin password is stored
as 15 and locks you out). So this app never sends typed text as a command. Every command
is built here from a known setting plus a value checked against the firmware's own limits,
and check_command() re-parses the final string before it goes out.

Never offered, on purpose:
  poweroff / shutdown   nothing over the air turns the node back on
  start ota             starts a WiFi access point for a firmware upload, someone has to be there
  set prv.key           gives the node another identity: every client loses it
  clkreboot, time       set the clock back or to anything: logins then fail (time must rise)
  set freq, erase, get acl, get prv.key, log, stats-*      serial only in the firmware
  gps, sensor set, bridge.*, adc.multiplier, extra.sf      board-specific hardware settings

Commands carry an optional "NN|" prefix that the firmware echoes in its reply (MyMesh.cpp,
"optional prefix (for companion radio CLI)"): that ties each reply to its command.
"""

# risk levels, shown before a change is sent
RISK_NONE = 0          # changes a value, undo by setting it back
RISK_SERVICE = 1       # affects the service the node gives the mesh (repeat, flood limits, power)
RISK_REBOOT = 2        # takes effect after a reboot, can make the node unreachable
RISK_ACCESS = 3        # can lock you out (passwords, permissions)

NAME_BAD_CHARS = "[]\\:,?*|"          # isValidName() + '|', which the prefix parser would see
MAX_NAME = 31                          # char node_name[32]
MAX_PASSWORD = 15                      # char password[16], guest_password[16]
MAX_OWNER = 119                        # char owner_info[120]
REGION_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#._-"
MAX_REGION = 30

LOOP_DETECT = ("off", "minimal", "moderate", "strict")


def _f(lo, hi):
    return {"kind": "float", "min": lo, "max": hi}


def _i(lo, hi):
    return {"kind": "int", "min": lo, "max": hi}


# section, key (as in "get <key>" / "set <key> <value>"), title, type, risk, note
SETTINGS = (
    ("Identity", "name", "Name", {"kind": "name"}, RISK_NONE,
     "Shown in adverts and contact lists. Up to 31 characters, no [ ] \\ : , ? * |"),
    ("Identity", "lat", "Latitude", _f(-90.0, 90.0), RISK_NONE, "Decimal degrees, goes into adverts"),
    ("Identity", "lon", "Longitude", _f(-180.0, 180.0), RISK_NONE, "Decimal degrees, goes into adverts"),
    ("Identity", "owner.info", "Owner info", {"kind": "owner"}, RISK_NONE,
     "Up to 119 characters; | starts a new line"),
    ("Access", "guest.password", "Guest password", {"kind": "password"}, RISK_ACCESS,
     "1 to 15 characters"),
    ("Access", "allow.read.only", "Read-only logins", {"kind": "onoff"}, RISK_ACCESS,
     "on: an unknown password still logs in, read only"),
    ("Radio", "tx", "Transmit power (dBm)", _i(-9, 22), RISK_SERVICE,
     "The chip's setting; a board with an amplifier sends more. Takes effect at once"),
    ("Radio", "af", "Airtime factor", _f(0.0, 9.0), RISK_SERVICE,
     "Waits af x airtime after sending: 1 = 50 % duty cycle, 9 = 10 %"),
    ("Radio", "rxdelay", "RX delay base", _f(0.0, 20.0), RISK_SERVICE, "0-20, 0 = off"),
    ("Radio", "txdelay", "Flood TX delay factor", _f(0.0, 2.0), RISK_SERVICE, "0-2"),
    ("Radio", "direct.txdelay", "Direct TX delay factor", _f(0.0, 2.0), RISK_SERVICE, "0-2"),
    ("Radio", "int.thresh", "Interference threshold", _i(0, 30), RISK_SERVICE, "dB above noise, 0 = off"),
    ("Radio", "cad", "Listen before talk (CAD)", {"kind": "onoff"}, RISK_SERVICE, ""),
    ("Radio", "radio.rxgain", "Boosted RX gain", {"kind": "onoff"}, RISK_SERVICE, ""),
    ("Radio", "agc.reset.interval", "AGC reset interval (s)", _i(0, 1020), RISK_SERVICE,
     "Rounded to 4 s, 0 = off"),
    ("Radio", "multi.acks", "Extra ACKs", _i(0, 2), RISK_SERVICE, "0-2"),
    ("Radio", "path.hash.mode", "Path hash size", {"kind": "choice", "choices":
     (("1 byte", "0"), ("2 bytes", "1"), ("3 bytes", "2"))}, RISK_SERVICE,
     "Bytes per hop in this node's own packets"),
    ("Routing", "repeat", "Repeat packets", {"kind": "onoff"}, RISK_SERVICE,
     "off: the node stops passing on traffic for everyone"),
    ("Routing", "flood.max", "Flood hops max", _i(0, 64), RISK_SERVICE, "0-64"),
    ("Routing", "flood.max.unscoped", "Unscoped flood hops max", _i(0, 64), RISK_SERVICE, "0-64"),
    ("Routing", "flood.max.advert", "Advert flood hops max", _i(0, 64), RISK_SERVICE, "0-64"),
    ("Routing", "loop.detect", "Loop detection", {"kind": "choice", "choices":
     tuple((c, c) for c in LOOP_DETECT)}, RISK_SERVICE, ""),
    ("Adverts", "advert.interval", "Local advert every (min)", {"kind": "interval",
     "min": 60, "max": 240}, RISK_NONE, "0 = off, else 60-240"),
    ("Adverts", "flood.advert.interval", "Flood advert every (h)", {"kind": "interval",
     "min": 3, "max": 168}, RISK_NONE, "0 = off, else 3-168"),
)

SECTIONS = ("Identity", "Access", "Radio", "Routing", "Adverts")

_BY_KEY = {s[1]: s for s in SETTINGS}

# actions: (key, title, command, risk, confirmation text or None)
# Titles are short: the action menu shows three buttons in a row on 320 px.
# The firmware does not answer "reboot" (it restarts at once): see NO_REPLY.
NO_REPLY = ("reboot",)

ACTIONS = (
    ("advert", "Flood advert", "advert", RISK_NONE, None),
    ("advert0", "Local advert", "advert.zerohop", RISK_NONE, None),
    ("clock", "Sync clock", "clock sync", RISK_NONE, None),
    ("discover", "Discover", "discover.neighbors", RISK_NONE, None),
    ("clearstats", "Clear stats", "clear stats", RISK_NONE,
     "Reset the packet and airtime counters?"),
    ("pson", "Saving on", "powersaving on", RISK_SERVICE,
     "Turn power saving on? An ESP32 node sleeps between packets after 2 minutes."),
    ("psoff", "Saving off", "powersaving off", RISK_NONE, None),
    ("reboot", "Reboot", "reboot", RISK_REBOOT,
     "Reboot the node? It is off the air for some seconds, and a radio change "
     "waiting for a reboot takes effect."),
    ("regsave", "Save regions", "region save", RISK_NONE, None),
)
_ACTION_CMDS = tuple(a[2] for a in ACTIONS)

# read-only commands answered with a value (besides "get <setting>")
READ_ONLY = ("ver", "board", "clock", "power", "neighbors", "get radio", "get role",
             "get public.key", "powersaving", "region", "region home", "region default",
             "region list allowed", "region list denied")


# --------------------------------------------------------------------------- #
# values
# --------------------------------------------------------------------------- #
def _num(text, kind):
    text = (text or "").strip()
    try:
        return int(text) if kind == "int" else float(text)
    except ValueError:
        return None


def _fmt_float(v):
    s = ("%.6f" % v).rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def check_value(key, text):
    """(value as the command needs it, None) or (None, error) for a setting's new value."""
    s = _BY_KEY.get(key)
    if s is None:
        return (None, "unknown setting")
    t = s[3]
    kind = t["kind"]
    text = "" if text is None else str(text)
    if "\n" in text or "\r" in text:
        return (None, "one line only")
    if kind == "name":
        v = text.strip()
        if not v:
            return (None, "a name cannot be empty")
        if len(v.encode()) > MAX_NAME:
            return (None, "at most %d characters" % MAX_NAME)
        for ch in NAME_BAD_CHARS:
            if ch in v:
                return (None, "%s is not allowed in a name" % ch)
        return (v, None)
    if kind == "password":
        v = text
        if not v:
            return (None, "cannot be empty over the air")
        if len(v.encode()) > MAX_PASSWORD:
            return (None, "at most %d characters: a longer one is cut off and then fails" % MAX_PASSWORD)
        if v != v.strip():
            return (None, "no spaces at the start or end")
        return (v, None)
    if kind == "owner":
        v = text.strip()
        if len(v.encode()) > MAX_OWNER:
            return (None, "at most %d characters" % MAX_OWNER)
        return (v, None)
    if kind == "onoff":
        v = text.strip().lower()
        if v not in ("on", "off"):
            return (None, "on or off")
        return (v, None)
    if kind == "choice":
        v = text.strip()
        for _lbl, val in t["choices"]:
            if v == val:
                return (v, None)
        return (None, "one of: %s" % ", ".join(c[1] for c in t["choices"]))
    if kind == "interval":
        n = _num(text, "int")
        if n is None:
            return (None, "a whole number")
        if n != 0 and not (t["min"] <= n <= t["max"]):
            return (None, "0 (off) or %d-%d" % (t["min"], t["max"]))
        return (str(n), None)
    if kind in ("int", "float"):
        n = _num(text, kind)
        if n is None:
            return (None, "a number" if kind == "float" else "a whole number")
        if not (t["min"] <= n <= t["max"]):
            return (None, "%s to %s" % (t["min"], t["max"]))
        return (str(n) if kind == "int" else _fmt_float(n), None)
    return (None, "unknown type")


def set_command(key, text):
    """("set <key> <value>", None) or (None, error)."""
    v, err = check_value(key, text)
    if err:
        return (None, err)
    if key == "owner.info" and v == "":
        return (None, "owner info cannot be emptied over the air; set a short text instead")
    return ("set %s %s" % (key, v), None)


def get_command(key):
    return "get %s" % key if key in _BY_KEY else None


def check_password(new, again):
    """The new admin password, entered twice. (command, None) or (None, error)."""
    if new != again:
        return (None, "the two passwords differ")
    if not new:
        return (None, "a password cannot be empty")
    if len(new.encode()) > MAX_PASSWORD:
        return (None, "at most %d characters: a longer one is cut off and then fails" % MAX_PASSWORD)
    if new != new.strip() or " " in new:
        return (None, "no spaces")
    return ("password %s" % new, None)


# --------------------------------------------------------------------------- #
# radio (freq, bandwidth, spreading factor, coding rate)
# --------------------------------------------------------------------------- #
BANDWIDTHS = ("7.8", "10.4", "15.6", "20.8", "31.25", "41.7", "62.5", "125", "250", "500")


def check_radio(freq, bw, sf, cr):
    """Normalised (freq, bw, sf, cr) strings, or raises ValueError. Limits as the firmware's,
    with the bandwidth limited to the values the SX126x can do."""
    f = _num(freq, "float")
    if f is None or not (150.0 <= f <= 2500.0):
        raise ValueError("frequency 150-2500 MHz")
    b = (bw or "").strip()
    if b.endswith(".0"):
        b = b[:-2]
    if b not in BANDWIDTHS:
        raise ValueError("bandwidth one of %s kHz" % ", ".join(BANDWIDTHS))
    s = _num(sf, "int")
    if s is None or not (5 <= s <= 12):
        raise ValueError("spreading factor 5-12")
    c = _num(cr, "int")
    if c is None or not (5 <= c <= 8):
        raise ValueError("coding rate 5-8")
    return (_fmt_float(f), b, str(s), str(c))


def radio_command(freq, bw, sf, cr):
    """'set radio f,bw,sf,cr': saved, applied after a reboot."""
    try:
        return ("set radio %s,%s,%s,%s" % check_radio(freq, bw, sf, cr), None)
    except ValueError as e:
        return (None, str(e))


def tempradio_command(freq, bw, sf, cr, minutes):
    """'tempradio f,bw,sf,cr,mins': applied at once, never saved, back after the time."""
    m = _num(minutes, "int")
    if m is None or not (1 <= m <= 120):
        return (None, "minutes 1-120")
    try:
        return ("tempradio %s,%s,%s,%s,%d" % (check_radio(freq, bw, sf, cr) + (m,)), None)
    except ValueError as e:
        return (None, str(e))


def parse_radio(reply):
    """'869.618,62.5,8,8' (from get radio) to (freq, bw, sf, cr) strings, or None."""
    parts = (reply or "").strip().split(",")
    if len(parts) != 4:
        return None
    try:
        f = _fmt_float(round(float(parts[0]), 4))   # the firmware prints float noise: 869.4500122
        b = parts[1].strip()
        if "." in b:
            b = b.rstrip("0").rstrip(".")
        return (f, b, str(int(parts[2])), str(int(parts[3])))
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# regions and permissions
# --------------------------------------------------------------------------- #
def check_region_name(name):
    name = (name or "").strip()
    if not name or len(name) > MAX_REGION:
        return (None, "1-%d characters" % MAX_REGION)
    for ch in name:
        if ch not in REGION_CHARS:
            return (None, "letters, digits and # . _ - only")
    if name in ("*", "<null>"):
        return (None, "reserved name")
    return (name, None)


def region_command(op, name=None, parent=None):
    """region put/remove/allowf/denyf/home/default <name> [parent]."""
    if op not in ("put", "remove", "allowf", "denyf", "home", "default"):
        return (None, "unknown region operation")
    n, err = check_region_name(name)
    if err:
        return (None, err)
    if op == "put" and parent:
        p, err = check_region_name(parent)
        if err:
            return (None, "parent: " + err)
        return ("region put %s %s" % (n, p), None)
    return ("region %s %s" % (op, n), None)


# setperm values, firmware ClientACL.h. 0 takes the client off the access list: it is a
# guest again, and needs the guest password to log in.
ROLES = (("Guest", 0), ("Read only", 1), ("Read/write", 2), ("Admin", 3))


def setperm_command(pubkey_hex, perms, own_pubkey_hex=None):
    """'setperm <pubkey> <perms>' for one client, by its full key: the firmware matches a
    shorter key as a prefix, which could also hit this badge. Refuses to take admin away
    from yourself."""
    h = (pubkey_hex or "").strip().lower()
    if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
        return (None, "the full public key in hex (64 characters)")
    if perms not in (0, 1, 2, 3):
        return (None, "unknown role")
    if own_pubkey_hex and own_pubkey_hex.lower() == h and perms != 3:
        return (None, "that would take admin away from this badge")
    return ("setperm %s %d" % (h, perms), None)


def neighbor_remove_command(pubkey_hex):
    h = (pubkey_hex or "").strip().lower()
    if len(h) < 2 or len(h) > 64 or len(h) % 2 or any(c not in "0123456789abcdef" for c in h):
        return (None, "a public key prefix in hex")
    return ("neighbor.remove %s" % h, None)


# --------------------------------------------------------------------------- #
# the gate: every command that leaves the badge passes here
# --------------------------------------------------------------------------- #
def check_command(cmd, own_pubkey_hex=None):
    """None if `cmd` is one this module builds, else the reason it is refused."""
    if not isinstance(cmd, str) or not cmd or cmd != cmd.strip() or "\n" in cmd or "\r" in cmd:
        return "malformed"
    if len(cmd) > 2 and cmd[2] == "|":
        return "prefix not allowed here"
    if cmd in READ_ONLY or cmd in _ACTION_CMDS:
        return None
    if cmd.startswith("get "):
        return None if cmd[4:] in _BY_KEY else "unknown setting"
    if cmd.startswith("set radio "):
        parts = cmd[10:].split(",")
        return None if len(parts) == 4 and radio_command(*parts)[0] == cmd else "bad radio values"
    if cmd.startswith("set "):
        rest = cmd[4:]
        key, sp, val = rest.partition(" ")
        if not sp or key not in _BY_KEY:
            return "unknown setting"
        return None if set_command(key, val)[0] == cmd else "bad value"
    if cmd.startswith("tempradio "):
        parts = cmd[10:].split(",")
        return None if len(parts) == 5 and tempradio_command(*parts)[0] == cmd else "bad radio values"
    if cmd.startswith("password "):
        pw = cmd[9:]
        return None if check_password(pw, pw)[0] == cmd else "bad password"
    if cmd.startswith("region "):
        p = cmd.split(" ")
        if len(p) in (3, 4) and region_command(p[1], p[2], p[3] if len(p) == 4 else None)[0] == cmd:
            return None
        return "bad region command"
    if cmd.startswith("setperm "):
        p = cmd.split(" ")
        if len(p) == 3 and p[2] in ("0", "1", "2", "3"):
            built, err = setperm_command(p[1], int(p[2]), own_pubkey_hex)
            return None if built == cmd else (err or "bad setperm")
        return "bad setperm"
    if cmd.startswith("neighbor.remove "):
        return None if neighbor_remove_command(cmd[16:])[0] == cmd else "bad neighbour key"
    return "not a command this app sends"


def tag_command(tag, cmd):
    """The command with the reply-matching prefix: two characters and '|'."""
    return "%02d|%s" % (tag % 100, cmd)


def split_reply(text):
    """(tag or None, reply text without the prefix and the firmware's '> ' / '-> ' marks)."""
    text = text or ""
    tag = None
    if len(text) >= 3 and text[2] == "|" and text[:2].isdigit():
        tag = int(text[:2])
        text = text[3:]
    t = text.strip()
    for mark in ("-> ", "> "):
        if t.startswith(mark):
            t = t[len(mark):]
            break
    if t == ">":
        t = ""
    return tag, t


def risk_of(cmd):
    """How careful to be before sending `cmd`."""
    if cmd.startswith("password ") or cmd.startswith("setperm ") or cmd.startswith(
            "set guest.password ") or cmd.startswith("set allow.read.only "):
        return RISK_ACCESS
    if cmd.startswith("set radio ") or cmd == "reboot":
        return RISK_REBOOT
    if cmd.startswith("set "):
        key = cmd[4:].partition(" ")[0]
        s = _BY_KEY.get(key)
        return s[4] if s else RISK_SERVICE
    for a in ACTIONS:
        if a[2] == cmd:
            return a[3]
    return RISK_NONE


def settings_in(section):
    return [s for s in SETTINGS if s[0] == section]


def setting(key):
    return _BY_KEY.get(key)
