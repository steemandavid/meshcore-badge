"""User settings of the MeshCore app: names, defaults and validation.

Pure Python, so it is testable on the desktop. The storage is anything that looks like
MicroPythonOS's SharedPreferences (get_int/get_string/get_bool/get_list and an editor with
put_*/commit); the manager passes the real one, the tests a dict.

Values are only accepted when they are valid: a corrupt or hand-edited preferences file must
never leave the app with, say, zero send attempts or an advert every minute.
"""

import mcbadge_autoreply
import mcbadge_presets
import mcbadge_scope

DEFAULT_QUICK_MESSAGES = ["OK", "Yes", "No", "On my way", "Where are you?", "Come to the bar"]
MIN_AUTO_ADVERT_H = 3          # NF-6: never flood an advert more often than this

# "preset" holds this marker for "my own values": MicroPythonOS's SharedPreferences gives
# the default back for a stored None, which kept the badge on the preset (fixed in 0.9.8).
CUSTOM_PRESET = "custom"

# name -> (type, default)
DEFAULTS = {
    # DMs: sends per round (1..4: the attempt counter on the air has 2 bits), see plan_retry()
    "dm_attempts": (int, 4),
    "retry_after_s": (int, 15),
    "max_messages": (int, 200),
    "max_contacts": (int, 100),       # F-DT-3; the phone app is told this number too
    # 0 = off; otherwise hours between automatic flood adverts
    "auto_advert_h": (int, 0),
    # a message that arrives while the app is not in front lights the LEDs in a colour per kind
    "led_notify": (bool, True),
    "notify_new_node": (bool, False),
    # The MeshCore phone app uses the badge as its radio over Bluetooth (F-CP-1); the PIN it
    # pairs with is made on first use (0 = not made yet)
    "companion": (bool, False),
    "companion_pin": (int, 0),
    # Chats tab: "recent" (newest message first) or "name"; channel list: "added" or "name"
    "chats_sort": (str, "recent"),
    "channel_sort": (str, "added"),
    # Days a channel's messages are kept (a channel can override it). 0 = keep everything.
    "retention_d": (int, 0),
    # Quiet hours: no system notification (so no buzzer) between these hours of the day.
    # Start == end means off. The LEDs still flash.
    "quiet_start": (int, 0),
    "quiet_end": (int, 0),
    # Add a chat node as a contact by itself when it is heard this near (in hops). 0 = off.
    "auto_add_hops": (int, 0),
    # Senders (the name on a channel message) whose channel messages are dropped
    "blocked_senders": (list, []),
    # This node's position, as decimal degrees ("51.0234"); empty = not advertised
    "lat": (str, ""),
    "lon": (str, ""),
    "quick_messages": (list, list(DEFAULT_QUICK_MESSAGES)),
    # title of a mcbadge_presets.PRESETS entry, or None when custom_radio is in use
    "preset": (str, mcbadge_presets.DEFAULT_PRESET),
    # {"freq": MHz, "sf": n, "bw": kHz, "cr": n, "power": dBm}; only valid when preset is None
    "custom_radio": (dict, None),
    "tx_power": (int, 22),
    # Region floods are scoped to (transport codes), without '#'; "" = unscoped. Repeaters
    # that deny unscoped floods only pass on scoped ones (see mcbadge_scope). Default to the
    # local region so MeshCore v1.19+ repeaters accept our floods; clear it for unscoped.
    "flood_scope": (str, "be"),
    # Bytes per hop the repeaters add to the path of our floods, minus one: 0 = 1 byte (the
    # default up to 0.9.8), 1 = 2 bytes, 2 = 3 bytes. Repeaters before firmware 1.14 drop 2 and
    # 3 bytes. Set under Messaging, or by the phone app (CMD_SET_PATH_HASH_MODE).
    "path_hash_mode": (int, 1),
    # Our position goes in our adverts (when one is set); the phone app's "advert location
    # policy" switches it (CMD_SET_OTHER_PARAMS)
    "advert_position": (bool, True),
    # Answer a message holding the word "test" with where it was heard, its hops and path
    # (mcbadge_autoreply). Off by default: it transmits by itself.
    "test_reply": (bool, False),
    # The start of that answer, e.g. "received in Dendermonde"; "" = "received"
    "test_reply_text": (str, ""),
}

MAX_QUICK_MESSAGES = 12
MAX_QUICK_LEN = 150
SORTS = {"chats_sort": ("recent", "name"), "channel_sort": ("added", "name")}
MAX_BLOCKED = 50
_RANGES = {
    "dm_attempts": (1, 4),
    "retry_after_s": (5, 120),
    "max_messages": (20, 500),
    "max_contacts": (10, 300),
    "auto_advert_h": (0, 24 * 30),
    "tx_power": (0, 22),
    "retention_d": (0, 365),
    "quiet_start": (0, 23),
    "quiet_end": (0, 23),
    "auto_add_hops": (0, 5),
    "companion_pin": (0, 999999),
    "path_hash_mode": (0, 2),
}


class Settings:
    """Read/write access to the settings, with defaults and validation.

    prefs: an object with get_int(key, default), get_string, get_bool, get_list, get_dict
    and edit() -> editor(put_int, put_string, put_bool, put_list, put_dict, commit).
    """

    def __init__(self, prefs, lock=None):
        """`lock`: given when `prefs` is the app's one shared preferences object, which other
        threads change too (see mcbadge_manager._PrefsEdit); every change then holds it."""
        self._prefs = prefs
        self._lock = lock

    def get(self, name):
        """The setting, or its default when it is missing or not valid."""
        typ, default = DEFAULTS[name]
        try:
            raw = self._read(name, typ, default)
            return self._clean(name, raw, default)
        except Exception:
            # unreadable or invalid: the default. The preference store is a file that an
            # interrupted write or an older app version can leave in any state.
            return default

    def check(self, name, value):
        """The reason a value cannot be stored, or None: validation without saving."""
        if name not in DEFAULTS:
            return "unknown setting"
        try:
            self._clean(name, value, None)
        except Exception as e:
            return str(e) or "invalid value"
        return None

    def set(self, name, value):
        """Validate and store a setting. Returns (ok, error_or_None)."""
        if name not in DEFAULTS:
            return (False, "unknown setting")
        typ, default = DEFAULTS[name]
        try:
            cleaned = self._clean(name, value, None)
        except Exception as e:       # also a value of the wrong type from an imported file
            return (False, str(e) or "invalid value")
        if self._lock is not None:
            self._lock.acquire()
        try:
            # The OS's SharedPreferences writes the whole file from this object's copy of
            # it. A private object would be stale (the manager writes channels, contacts and
            # the rest), so reload it first; the shared one, under its lock, is current.
            if self._lock is None and hasattr(self._prefs, "load"):
                self._prefs.load()
            ed = self._prefs.edit()
            if typ is int:
                ed.put_int(name, cleaned)
            elif typ is bool:
                ed.put_bool(name, cleaned)
            elif typ is str:
                if name == "preset" and cleaned is None:
                    cleaned = CUSTOM_PRESET      # a stored None reads back as the default
                ed.put_string(name, cleaned)
            else:
                if typ is list:
                    ed.put_list(name, cleaned)
                else:
                    ed.put_dict(name, cleaned)
            ed.commit()
        except Exception as e:
            return (False, str(e))
        finally:
            if self._lock is not None:
                self._lock.release()
        return (True, None)

    def _read(self, name, typ, default):
        p = self._prefs
        if typ is int:
            return p.get_int(name, default)
        if typ is bool:
            return p.get_bool(name, default)
        if typ is str:
            return p.get_string(name, default)
        if typ is list:
            return p.get_list(name, default)
        return p.get_dict(name, default)

    @staticmethod
    def _clean(name, value, default):
        """The validated value; raises ValueError when it cannot be used at all."""
        typ, _ = DEFAULTS[name]
        if name in _RANGES:
            try:
                v = int(value)
            except (TypeError, ValueError):
                if default is None:
                    raise ValueError("%s must be a number" % name)
                return default
            lo, hi = _RANGES[name]
            if name == "auto_advert_h" and 0 < v < MIN_AUTO_ADVERT_H:
                # NF-6: a flood advert more often than every 3 hours is not allowed. An old or
                # hand-edited value below the floor means "off", never "every hour".
                v = 0 if default is not None else lo
                if default is None:
                    raise ValueError("automatic adverts: 0 (off), or at least %d hours"
                                     % MIN_AUTO_ADVERT_H)
            if v < lo or v > hi:
                if default is None:
                    raise ValueError("%s must be %d to %d" % (name, lo, hi))
                return default
            return v
        if typ is bool:
            return bool(value)
        if name in SORTS:
            if value in SORTS[name]:
                return value
            if default is None:
                raise ValueError("%s must be one of %s" % (name, ", ".join(SORTS[name])))
            return default
        if name == "blocked_senders":
            return clean_names(value, default)
        if name in ("lat", "lon"):
            text = ("" if value is None else str(value)).strip().replace(",", ".")
            if text == "":
                return ""
            try:
                v = float(text)
            except (TypeError, ValueError):
                if default is None:
                    raise ValueError("a number in decimal degrees, e.g. 51.0234")
                return default
            if abs(v) > (90 if name == "lat" else 180):
                if default is None:
                    raise ValueError("between -%d and %d" % (90 if name == "lat" else 180,
                                                             90 if name == "lat" else 180))
                return default
            return text
        if name == "flood_scope":
            try:
                return mcbadge_scope.clean_region(value)
            except ValueError:
                if default is None:
                    raise
                return default
        if name == "test_reply_text":
            if value is not None and not isinstance(value, str):
                if default is None:
                    raise ValueError("must be text")
                return default
            return mcbadge_autoreply.clean_text(value)
        if name == "quick_messages":
            return clean_quick_messages(value, default)
        if name == "preset":
            if value is None or value == "" or value == CUSTOM_PRESET:
                return None
            if value not in mcbadge_presets.preset_titles():
                raise ValueError("unknown preset")
            return value
        if name == "custom_radio":
            if not value:              # no custom configuration: the preset is used
                return None            # (SharedPreferences returns {} for a missing dict)
            ok, err = mcbadge_presets.check_radio(value)
            if not ok:
                raise ValueError(err)
            return dict(value)
        raise ValueError("unknown setting")

    # --- derived settings ------------------------------------------------- #
    def radio(self):
        """The radio parameters in use: a dict {"freq", "sf", "bw", "cr", "power"}.

        A custom configuration wins over the preset; the transmit power is always `tx_power`
        (a power stored in an older custom configuration is ignored)."""
        custom = self.get("custom_radio")
        if custom and self.get("preset") is None:
            out = dict(custom)
            out["power"] = self.get("tx_power")
            return out
        radio = dict(mcbadge_presets.preset_radio(self.get("preset")))
        radio["power"] = self.get("tx_power")
        return radio


def clean_names(value, default=None):
    """A tidy list of names: stripped, non-empty, no duplicates, capped."""
    if not isinstance(value, (list, tuple)):
        if default is None:
            raise ValueError("must be a list")
        return default
    out = []
    for item in value:
        if isinstance(item, str) and item.strip() and item.strip() not in out:
            out.append(item.strip()[:64])
        if len(out) >= MAX_BLOCKED:
            break
    return out


def in_quiet_hours(start, end, hour):
    """True when `hour` (0..23) falls in the quiet hours. start == end: off."""
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end          # over midnight, e.g. 22 .. 7


def clean_quick_messages(value, default=None):
    """A tidy quick-message list: stripped, non-empty, no duplicates, capped in count and size."""
    if not isinstance(value, (list, tuple)):
        if default is None:
            raise ValueError("quick messages must be a list")
        return default
    out = []
    for item in value:
        if not isinstance(item, str):
            continue                       # a corrupted entry is dropped, not stringified
        text = item.strip()
        if text and text not in out:
            out.append(text[:MAX_QUICK_LEN])
        if len(out) >= MAX_QUICK_MESSAGES:
            break
    if not out and default is not None:
        return default
    return out
