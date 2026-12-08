"""The MeshCore companion protocol (F-CP-1): the official MeshCore phone app uses the badge as
its radio.

Pure Python, testable on the desktop; the transport (BLE Nordic UART, mcbadge_ble) only moves
frames. One frame is one command from the app or one answer or push from us, at most 172
bytes. From the MeshCore firmware (examples/companion_radio/MyMesh.cpp, v1.18;
docs/companion_protocol.md).

Everything here runs on the manager's worker thread: the transport queues the frames it
receives, `poll` handles them, and manager events (subscriber callbacks, also on the worker
thread) become pushes. The badge stays the node: its identity, contacts, channels and
messages are the ones the app sees. What the app may not do here: export or import the
private key, sign, factory reset, reboot, or send commands to a repeater (the app's write
rules stay as they are on the badge).
"""

import struct

import mcbadge_channel
import mcbadge_scope

mcbadge_scope_key = mcbadge_scope.region_key

# commands (app -> badge)
CMD_APP_START = 1
CMD_SEND_TXT_MSG = 2
CMD_SEND_CHANNEL_TXT_MSG = 3
CMD_GET_CONTACTS = 4
CMD_GET_DEVICE_TIME = 5
CMD_SET_DEVICE_TIME = 6
CMD_SEND_SELF_ADVERT = 7
CMD_SET_ADVERT_NAME = 8
CMD_ADD_UPDATE_CONTACT = 9
CMD_SYNC_NEXT_MESSAGE = 10
CMD_SET_RADIO_PARAMS = 11
CMD_SET_RADIO_TX_POWER = 12
CMD_RESET_PATH = 13
CMD_SET_ADVERT_LATLON = 14
CMD_REMOVE_CONTACT = 15
CMD_REBOOT = 19
CMD_GET_BATT_AND_STORAGE = 20
CMD_DEVICE_QUERY = 22
CMD_EXPORT_PRIVATE_KEY = 23
CMD_IMPORT_PRIVATE_KEY = 24
CMD_GET_CONTACT_BY_KEY = 30
CMD_GET_CHANNEL = 31
CMD_SET_CHANNEL = 32
CMD_SIGN_START = 33
CMD_SIGN_DATA = 34
CMD_SIGN_FINISH = 35
CMD_SET_DEVICE_PIN = 37
CMD_GET_ADVERT_PATH = 42
CMD_SET_FLOOD_SCOPE_KEY = 54
CMD_SET_PATH_HASH_MODE = 61
CMD_SET_TUNING_PARAMS = 21
CMD_SET_OTHER_PARAMS = 38
CMD_GET_TUNING_PARAMS = 43
CMD_SET_AUTOADD_CONFIG = 58
CMD_GET_AUTOADD_CONFIG = 59
CMD_GET_ALLOWED_REPEAT_FREQ = 60
CMD_SET_DEFAULT_FLOOD_SCOPE = 63
CMD_GET_DEFAULT_FLOOD_SCOPE = 64
CMD_FACTORY_RESET = 51

# answers and pushes (badge -> app)
RESP_OK = 0
RESP_ERR = 1
RESP_CONTACTS_START = 2
RESP_CONTACT = 3
RESP_END_OF_CONTACTS = 4
RESP_SELF_INFO = 5
RESP_SENT = 6
RESP_CONTACT_MSG_RECV = 7
RESP_CHANNEL_MSG_RECV = 8
RESP_CURR_TIME = 9
RESP_NO_MORE_MESSAGES = 10
RESP_BATT_AND_STORAGE = 12
RESP_DEVICE_INFO = 13
RESP_DISABLED = 15
RESP_CONTACT_MSG_RECV_V3 = 16
RESP_CHANNEL_MSG_RECV_V3 = 17
RESP_CHANNEL_INFO = 18
RESP_ADVERT_PATH = 22
RESP_TUNING_PARAMS = 23
RESP_AUTOADD_CONFIG = 25
RESP_ALLOWED_REPEAT_FREQ = 26
RESP_DEFAULT_FLOOD_SCOPE = 28
PUSH_ADVERT = 0x80
PUSH_PATH_UPDATED = 0x81
PUSH_SEND_CONFIRMED = 0x82
PUSH_MSG_WAITING = 0x83
PUSH_NEW_ADVERT = 0x8A

ERR_UNSUPPORTED = 1
ERR_NOT_FOUND = 2
ERR_TABLE_FULL = 3
ERR_BAD_STATE = 4
ERR_ILLEGAL_ARG = 6

DISABLED_COMMANDS = (CMD_EXPORT_PRIVATE_KEY, CMD_IMPORT_PRIVATE_KEY, CMD_SIGN_START,
                     CMD_SIGN_DATA, CMD_SIGN_FINISH, CMD_FACTORY_RESET, CMD_REBOOT,
                     CMD_SET_DEVICE_PIN)

FIRMWARE_VER_CODE = 10          # the frame layouts below are those of protocol version 10
MAX_FRAME = 172
MAX_CONTACTS = 100
MAX_CHANNELS = 8
OFFLINE_QUEUE = 32
MAX_OUT = 64                    # frames waiting for the transport; older ones are dropped
MAX_PATH = 64
OUT_PATH_UNKNOWN = 0xFF
TXT_TYPE_PLAIN = 0
ADV_TYPE_CHAT = 1
MANUFACTURER = "Fri3d Camp badge 2026"
BUILD_DATE = "7 Dec 2026"


def _pad(data, n):
    data = bytes(data or b"")[:n]
    return data + b"\x00" * (n - len(data))


def _name32(name):
    """A name for a 32-byte field: at most 31 bytes, so a NUL always ends it (the phone app
    reads it as a C string), and never cut inside a UTF-8 character."""
    return _pad(mcbadge_channel.utf8_cut((name or "").encode("utf-8"), 31), 32)


def _cstr(frame, start=0):
    """Text up to the first NUL (or the end), as str; bad UTF-8 is replaced."""
    raw = bytes(frame[start:])
    i = raw.find(b"\x00")
    if i >= 0:
        raw = raw[:i]
    try:
        return raw.decode("utf-8")
    except Exception:
        return "".join(chr(b) if 32 <= b < 127 else "?" for b in raw)


def _e6(value):
    try:
        return int(round(float(value) * 1000000))
    except (TypeError, ValueError):
        return 0


def _snr4(snr):
    try:
        v = int(round(float(snr) * 4))
    except (TypeError, ValueError):
        return 0
    return max(-128, min(127, v)) & 0xFF


def contact_frame(code, c, lastmod=0):
    """A contact in the firmware's layout (writeContactRespFrame): 148 bytes."""
    path = c.get("path")
    if isinstance(path, str):
        try:
            path = bytes.fromhex(path)
        except ValueError:
            path = None
    if path is None:
        plen = OUT_PATH_UNKNOWN
        path = b""
    else:
        plen = c.get("path_raw") or len(path)
    flags = 1 if c.get("fav") else 0
    return (bytes([code]) + bytes.fromhex(c["pubkey"]) +
            bytes([int(c.get("type") or ADV_TYPE_CHAT) & 0xFF, flags, plen & 0xFF]) +
            _pad(path, MAX_PATH) + _name32(c.get("name")) +
            struct.pack("<IiiI", int(c.get("advert_ts") or c.get("timestamp") or 0) & 0xFFFFFFFF,
                        _e6(c.get("lat")), _e6(c.get("lon")), int(lastmod) & 0xFFFFFFFF))


class Companion:
    """One app connection at a time. `on_frame` takes a command, `take_out` gives the frames
    to send, in order. `connected` decides whether pushes go out; queued messages wait for
    the app either way (the firmware's offline queue)."""

    def __init__(self, manager, pin=0):
        self.m = manager
        self.pin = pin
        self.connected = False
        self.app_ver = 0
        self.app_name = ""
        self._out = []
        self._in = []
        self._queue = []                 # messages for CMD_SYNC_NEXT_MESSAGE
        self._acks = {}                  # id(msg) -> (first ack bytes, sent ms)
        self._lastmod = {}               # pubkey hex -> when the app last saw it change
        self.stats = {"rx": 0, "tx": 0, "dropped": 0}
        manager.add_subscriber(self._on_event)

    def close(self):
        try:
            self.m.remove_subscriber(self._on_event)
        except Exception:
            pass

    # --- transport side ------------------------------------------------------ #
    def set_connected(self, on):
        self.connected = bool(on)
        if not on:
            self._out = []               # answers for an app that left are of no use
            try:
                self.m.set_phone_scope(None)     # the phone's scope was for its session only
            except Exception:
                pass
            # app_ver stays: messages queued meanwhile use the layout that app reads

    def feed(self, frame):
        """From the transport (any thread): queue a received frame for `poll`."""
        if frame:
            self._in.append(bytes(frame))

    def poll(self):
        """On the worker thread: handle the frames received so far. True if any."""
        did = False
        while self._in:
            frame = self._in.pop(0)
            did = True
            try:
                self.on_frame(frame)
            except Exception as e:
                print("MeshCore companion: command %d failed: %r" % (frame[0], e))
                self._err(ERR_ILLEGAL_ARG)
        return did

    def take_out(self):
        """The next frame to send, or None."""
        if self._out:
            return self._out.pop(0)
        return None

    def _write(self, frame):
        if len(frame) > MAX_FRAME:
            frame = frame[:MAX_FRAME]
        if len(self._out) >= MAX_OUT:
            self._out.pop(0)
            self.stats["dropped"] += 1
        self._out.append(bytes(frame))
        self.stats["tx"] += 1

    def _ok(self):
        self._write(bytes([RESP_OK]))

    def _err(self, code):
        self._write(bytes([RESP_ERR, code]))

    # --- commands -------------------------------------------------------------- #
    def on_frame(self, f):
        self.stats["rx"] += 1
        cmd = f[0]
        n = len(f)
        m = self.m
        if cmd in DISABLED_COMMANDS:
            self._write(bytes([RESP_DISABLED]))
        elif cmd == CMD_DEVICE_QUERY and n >= 2:
            self.app_ver = f[1]
            self._write(self._device_info())
        elif cmd == CMD_APP_START and n >= 8:
            self.app_name = _cstr(f, 8)
            self._write(self._self_info())
        elif cmd == CMD_GET_CONTACTS:
            since = struct.unpack_from("<I", f, 1)[0] if n >= 5 else 0
            self._send_contacts(since)
        elif cmd == CMD_GET_CONTACT_BY_KEY and n >= 33:
            c = m.get_contact(bytes(f[1:33]).hex())
            if c is None:
                self._err(ERR_NOT_FOUND)
            else:
                self._write(contact_frame(RESP_CONTACT, c, self._lastmod.get(c["pubkey"], 0)))
        elif cmd == CMD_ADD_UPDATE_CONTACT and n >= 36:
            self._add_update_contact(f)
        elif cmd == CMD_REMOVE_CONTACT and n >= 33:
            if m.remove_contact(bytes(f[1:33]).hex()) is False:
                self._err(ERR_NOT_FOUND)
            else:
                self._ok()
        elif cmd == CMD_RESET_PATH and n >= 33:
            pub = bytes(f[1:33]).hex()
            if m.get_contact(pub) is None:
                self._err(ERR_NOT_FOUND)
            else:
                m.reset_path(pub)
                self._ok()
        elif cmd == CMD_SEND_TXT_MSG and n >= 14:
            self._send_dm(f)
        elif cmd == CMD_SEND_CHANNEL_TXT_MSG and n >= 7:
            self._send_channel(f)
        elif cmd == CMD_SYNC_NEXT_MESSAGE:
            if self._queue:
                self._write(self._queue.pop(0))
            else:
                self._write(bytes([RESP_NO_MORE_MESSAGES]))
        elif cmd == CMD_GET_DEVICE_TIME:
            self._write(struct.pack("<BI", RESP_CURR_TIME, int(self._now() or 0)))
        elif cmd == CMD_SET_DEVICE_TIME and n >= 5:
            self._set_time(struct.unpack_from("<I", f, 1)[0])
        elif cmd == CMD_SEND_SELF_ADVERT:
            # byte 1: 1 = flood, else zero-hop (as the firmware). Signing takes ~1.7 s: a job,
            # so the worker keeps receiving; answered at once, like the firmware does.
            if m.get_identity()[0] is None:
                self._err(ERR_BAD_STATE)
            else:
                m._spawn(m.advertise, (n >= 2 and f[1] == 1,), "advert")
                self._ok()
        elif cmd == CMD_SET_ADVERT_NAME and n >= 2:
            name = _cstr(f, 1).strip()[:31]
            self._ok() if name and m.set_nickname(name) is not False else self._err(ERR_ILLEGAL_ARG)
        elif cmd == CMD_SET_ADVERT_LATLON and n >= 9:
            self._set_position(f)
        elif cmd == CMD_SET_OTHER_PARAMS and n >= 2:
            # manual add (acted on: automatic contacts off, or on for nodes up to 5 hops),
            # telemetry modes and multi-acks (kept), advert location policy (acted on)
            hops = m.get_setting("auto_add_hops")
            if f[1]:
                m.set_setting("auto_add_hops", 0)
            elif not hops:
                m.set_setting("auto_add_hops", 5)
            if n >= 3:
                m.set_phone_opts(telemetry=f[2])
            if n >= 4:
                m.set_setting("advert_position", f[3] != 0)
            if n >= 5:
                m.set_phone_opts(multi_acks=f[4])
            self._ok()
        elif cmd == CMD_SET_TUNING_PARAMS and n >= 9:
            rx, af = struct.unpack("<II", bytes(f[1:9]))
            self._ok() if m.set_phone_opts(rx_delay=rx, airtime=af) else self._err(ERR_BAD_STATE)
        elif cmd == CMD_GET_TUNING_PARAMS:
            self._write(struct.pack("<BII", RESP_TUNING_PARAMS, m.phone_opt("rx_delay"),
                                    m.phone_opt("airtime", 1000)))
        elif cmd == CMD_SET_AUTOADD_CONFIG and n >= 2:
            ok = m.set_phone_opts(autoadd=f[1], autoadd_hops=min(f[2], 64) if n >= 3 else 0)
            self._ok() if ok else self._err(ERR_BAD_STATE)
        elif cmd == CMD_GET_AUTOADD_CONFIG:
            self._write(bytes([RESP_AUTOADD_CONFIG, m.phone_opt("autoadd") & 0xFF,
                               m.phone_opt("autoadd_hops") & 0xFF]))
        elif cmd == CMD_GET_ALLOWED_REPEAT_FREQ:
            self._write(bytes([RESP_ALLOWED_REPEAT_FREQ]))      # a badge never repeats
        elif cmd == CMD_SET_DEFAULT_FLOOD_SCOPE:
            # the badge's own flood scope setting: a public region by name (its key must be
            # the one the name gives: private regions are not supported)
            name = _cstr(bytes(f[1:32])) if n >= 1 + 31 + 16 else ""
            if name and mcbadge_scope_key(name) != bytes(f[32:48]):
                self._err(ERR_ILLEGAL_ARG)
            else:
                ok, _ = m.set_setting("flood_scope", name)
                self._ok() if ok else self._err(ERR_ILLEGAL_ARG)
        elif cmd == CMD_GET_DEFAULT_FLOOD_SCOPE:
            name = m.get_setting("flood_scope") or ""
            if name:
                self._write(bytes([RESP_DEFAULT_FLOOD_SCOPE]) + _pad(name.encode(), 31) +
                            mcbadge_scope_key(name))
            else:
                self._write(bytes([RESP_DEFAULT_FLOOD_SCOPE]))
        elif cmd == CMD_SET_PATH_HASH_MODE and n >= 3 and f[1] == 0:
            ok, _ = m.set_setting("path_hash_mode", f[2])     # 0..2, as the firmware
            self._ok() if ok else self._err(ERR_ILLEGAL_ARG)
        elif cmd == CMD_SET_FLOOD_SCOPE_KEY and n >= 2 and f[1] in (0, 1):
            # 0: the scope key that follows (none: back to the badge's own), 1: unscoped
            if f[1] == 1:
                m.set_phone_scope("-")
            elif n >= 18 and any(f[2:18]):
                m.set_phone_scope(bytes(f[2:18]))
            else:
                m.set_phone_scope(None)
            self._ok()
        elif cmd == CMD_GET_ADVERT_PATH and n >= 2 + 7:
            found = m.advert_path(bytes(f[2:9]))      # a 7-byte key prefix, as the firmware
            if found is None:
                self._err(ERR_NOT_FOUND)
            else:
                when, raw, path = found
                self._write(struct.pack("<BIB", RESP_ADVERT_PATH, int(when) & 0xFFFFFFFF, raw) + path)
        elif cmd == CMD_SET_RADIO_PARAMS and n >= 11:
            # as the firmware: freq in kHz, bandwidth in Hz (uint32 LE), SF, CR, then
            # optionally "client repeat", which a badge does not do
            freq, bw = struct.unpack("<II", bytes(f[1:9]))
            if n >= 12 and f[11]:
                self._err(ERR_ILLEGAL_ARG)
            else:
                ok, err = self.m.set_radio_params(freq / 1000.0, bw / 1000.0, f[9], f[10])
                if not ok:
                    print("MeshCore companion: radio settings refused:", err)
                self._ok() if ok else self._err(ERR_ILLEGAL_ARG)
        elif cmd == CMD_SET_RADIO_TX_POWER and n >= 2:
            ok, _ = m.set_setting("tx_power", f[1])
            self._ok() if ok else self._err(ERR_ILLEGAL_ARG)
        elif cmd == CMD_GET_BATT_AND_STORAGE:
            self._write(struct.pack("<BHII", RESP_BATT_AND_STORAGE, self._battery_mv(), 0, 0))
        elif cmd == CMD_GET_CHANNEL and n >= 2:
            self._get_channel(f[1])
        elif cmd == CMD_SET_CHANNEL and n >= 2 + 32 + 32:
            self._err(ERR_UNSUPPORTED)            # 256-bit channel keys, as the firmware
        elif cmd == CMD_SET_CHANNEL and n >= 2 + 32 + 16:
            self._set_channel(f[1], _cstr(bytes(f[2:34])), bytes(f[34:50]))
        else:
            # remembered (newest last), so a phone app's "unsupported command" can be traced
            self.unsupported = (getattr(self, "unsupported", [])[-9:]) + [(cmd, n)]
            print("MeshCore companion: unsupported command %d (%d bytes)" % (cmd, n))
            self._err(ERR_UNSUPPORTED)

    def _hash_mode(self):
        try:
            return int(self.m.get_setting("path_hash_mode")) & 3
        except Exception:
            return 0

    def _max_contacts(self):
        try:
            return int(self.m.get_setting("max_contacts"))
        except Exception:
            return MAX_CONTACTS

    def _now(self):
        try:
            return self.m.now_s()
        except Exception:
            return None

    def _device_info(self):
        return (struct.pack("<BBBBI", RESP_DEVICE_INFO, FIRMWARE_VER_CODE, min(255, self._max_contacts() // 2),
                            MAX_CHANNELS, self.pin & 0xFFFFFFFF) +
                _pad(BUILD_DATE.encode(), 12) + _pad(MANUFACTURER.encode(), 40) +
                _pad(("badge-" + self._app_version()).encode(), 20) +
                bytes([0, self._hash_mode()]))       # client repeat: never; path hash mode

    def _app_version(self):
        """The version in MANIFEST.JSON next to this module."""
        try:
            import json
            here = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
            with open(here + "/MANIFEST.JSON") as fh:
                return json.load(fh).get("version") or "?"
        except Exception:
            return "?"

    def _self_info(self):
        m = self.m
        pub, _ = m.get_identity()
        r = m.radio() or {}
        pos = m.position() or (0, 0)
        manual = 0 if m.get_setting("auto_add_hops") else 1
        return (struct.pack("<BBBB", RESP_SELF_INFO, ADV_TYPE_CHAT, int(r.get("power") or 0), 22) +
                _pad(pub, 32) + struct.pack("<ii", _e6(pos[0]), _e6(pos[1])) +
                bytes([m.phone_opt("multi_acks") & 0xFF,
                       1 if m.get_setting("advert_position") else 0,
                       m.phone_opt("telemetry") & 0xFF, manual]) +
                struct.pack("<IIBB", int(round(float(r.get("freq") or 0) * 1000)),
                            int(round(float(r.get("bw") or 0) * 1000)),
                            int(r.get("sf") or 0), int(r.get("cr") or 0)) +
                mcbadge_channel.utf8_cut(m.nickname().encode("utf-8"), 31))

    def _send_contacts(self, since):
        contacts = self.m.get_contacts()
        self._write(struct.pack("<BI", RESP_CONTACTS_START, len(contacts)))
        newest = 0
        for c in contacts:
            lm = self._lastmod.setdefault(c["pubkey"], 1)
            if lm > since:
                self._write(contact_frame(RESP_CONTACT, c, lm))
                newest = max(newest, lm)
        self._write(struct.pack("<BI", RESP_END_OF_CONTACTS, newest))

    def _touch(self, pub):
        """A contact changed: the next "contacts since" includes it."""
        now = int(self._now() or 0)
        self._lastmod[pub] = max(now, max(self._lastmod.values() or [1]) + 1)

    def _add_update_contact(self, f):
        pub = bytes(f[1:33]).hex()
        ctype = f[33]
        plen = f[35]
        name = _cstr(bytes(f[100:132])) if len(f) >= 132 else ""
        m = self.m
        if m.get_contact(pub) is None:
            if len(m.get_contacts()) >= self._max_contacts():
                self._err(ERR_TABLE_FULL)
                return
            ok, err = m.add_contact(pub, name or None, ctype)
            if not ok:
                self._err(ERR_ILLEGAL_ARG)
                return
        if plen != OUT_PATH_UNKNOWN and len(f) >= 100:
            size = (plen >> 6) + 1
            hops = plen & 0x3F
            if size > 3 or hops * size > 64:         # size 4 is reserved; 64 bytes of path
                self._err(ERR_ILLEGAL_ARG)
                return
            route = bytes(f[36:36 + hops * size])
            text = ",".join(route[i:i + size].hex() for i in range(0, len(route), size))
            ok, err = m.set_contact_path(pub, text)
            if not ok:
                self._err(ERR_ILLEGAL_ARG)
                return
        self._touch(pub)
        self._ok()

    def _send_dm(self, f):
        txt_type = f[1]
        prefix = bytes(f[7:13]).hex()
        text = _cstr(f, 13)
        pub = None
        for c in self.m.get_contacts():
            if c["pubkey"].startswith(prefix):
                pub = c["pubkey"]
                break
        if pub is None:
            self._err(ERR_NOT_FOUND)
            return
        if txt_type != TXT_TYPE_PLAIN:
            self._err(ERR_UNSUPPORTED)       # repeater commands stay with the badge's own rules
            return
        ok, err = self.m.send_dm(pub, text)
        if not ok:
            print("MeshCore companion: DM not sent:", err)
            self._err(ERR_TABLE_FULL)
            return
        msgs = self.m.get_dm_messages(pub)
        msg = msgs[-1] if msgs else {}
        ack = bytes.fromhex(msg.get("ack") or "00000000")
        c = self.m.get_contact(pub) or {}
        flood = 0 if c.get("path") is not None else 1
        self._acks[id(msg)] = (ack, self._ms())
        while len(self._acks) > 16:
            self._acks.pop(next(iter(self._acks)))
        timeout = 3000 if not flood else 12000
        self._write(struct.pack("<BB", RESP_SENT, flood) + ack + struct.pack("<I", timeout))

    def _send_channel(self, f):
        idx = f[2]
        text = _cstr(f, 7)
        names = self._channel_names()
        if f[1] != TXT_TYPE_PLAIN:
            self._err(ERR_UNSUPPORTED)
        elif idx >= len(names):
            self._err(ERR_NOT_FOUND)
        elif self.m.send_group_text(names[idx], mcbadge_channel.fit_group_text(self.m.nickname(), text)):
            self._ok()
        else:
            self._err(ERR_BAD_STATE)

    def _set_time(self, secs):
        now = self._now()
        if now is not None and secs < now:
            self._err(ERR_ILLEGAL_ARG)          # as the firmware: the clock only goes forward
            return
        try:
            self.m.set_clock(secs)              # the phone is trusted: no second source needed
        except Exception:
            pass
        self._ok()

    def _set_position(self, f):
        lat, lon = struct.unpack_from("<ii", f, 1)
        if not (-90000000 <= lat <= 90000000 and -180000000 <= lon <= 180000000):
            self._err(ERR_ILLEGAL_ARG)
            return
        if lat == 0 and lon == 0:
            vals = ("", "")
        else:
            vals = ("%.6f" % (lat / 1e6), "%.6f" % (lon / 1e6))
        ok1, _ = self.m.set_setting("lat", vals[0])
        ok2, _ = self.m.set_setting("lon", vals[1])
        self._ok() if ok1 and ok2 else self._err(ERR_ILLEGAL_ARG)

    def _battery_mv(self):
        try:
            from mpos import BatteryManager
            return int(BatteryManager.read_battery_voltage() * 1000) & 0xFFFF
        except Exception:
            return 0

    def _channel_names(self):
        """Channel slots are the badge's channels in the order they were added."""
        return [c.name for c in self.m.get_channels()][:MAX_CHANNELS]

    def _get_channel(self, idx):
        chans = self.m.get_channels()[:MAX_CHANNELS]
        if idx < len(chans):
            ch = chans[idx]
            self._write(bytes([RESP_CHANNEL_INFO, idx]) + _name32(ch.name) +
                        _pad(ch.secret, 16))
        elif idx < MAX_CHANNELS:
            # an empty slot, as the firmware reports one
            self._write(bytes([RESP_CHANNEL_INFO, idx]) + b"\x00" * 48)
        else:
            self._err(ERR_NOT_FOUND)

    def _set_channel(self, idx, name, secret):
        m = self.m
        names = self._channel_names()
        if idx >= MAX_CHANNELS:
            self._err(ERR_NOT_FOUND)
            return
        if not name or secret == b"\x00" * 16:
            # clearing a slot removes that channel
            if idx < len(names) and m.remove_channel(names[idx]):
                self._ok()
            elif idx >= len(names):
                self._ok()
            else:
                self._err(ERR_ILLEGAL_ARG)      # the public channel stays
            return
        existing = m.get_channel(name)
        if existing is not None and bytes(existing.secret[:16]) == secret:
            self._ok()
            return
        if idx < len(names) and names[idx] != name:
            m.remove_channel(names[idx])
        elif existing is not None:
            m.remove_channel(name)
        ok, err = m.add_channel(name, secret.hex())
        if ok:
            self._ok()
        else:
            print("MeshCore companion: channel not set:", err)
            self._err(ERR_ILLEGAL_ARG)

    @staticmethod
    def _ms():
        try:
            import time
            return time.ticks_ms()
        except AttributeError:
            import time
            return int(time.time() * 1000)

    # --- events from the manager -> pushes and queued messages ----------------- #
    def _queue_msg(self, frame):
        if len(self._queue) >= OFFLINE_QUEUE:
            # as the firmware: the oldest channel message goes first, else the oldest
            for i, q in enumerate(self._queue):
                if q[0] in (RESP_CHANNEL_MSG_RECV, RESP_CHANNEL_MSG_RECV_V3):
                    del self._queue[i]
                    break
            else:
                self._queue.pop(0)
        self._queue.append(frame[:MAX_FRAME])
        if self.connected:
            self._write(bytes([PUSH_MSG_WAITING]))

    def _hops(self, msg):
        h = msg.get("hops")
        return 0xFF if h is None else int(h) & 0xFF

    def _msg_head(self, v3_code, old_code, msg):
        if self.app_ver >= 3:
            return bytes([v3_code, _snr4(msg.get("snr")), 0, 0])
        return bytes([old_code])

    def _on_event(self, event, data):
        try:
            if event == "message":
                channel, msg = data
                if not msg.get("incoming"):
                    return
                names = self._channel_names()
                if channel not in names:
                    return
                text = "%s: %s" % (msg.get("sender") or "?", msg.get("text") or "")
                self._queue_msg(self._msg_head(RESP_CHANNEL_MSG_RECV_V3, RESP_CHANNEL_MSG_RECV, msg) +
                                bytes([names.index(channel), self._hops(msg), TXT_TYPE_PLAIN]) +
                                struct.pack("<I", int(msg.get("ts") or 0) & 0xFFFFFFFF) +
                                text.encode("utf-8"))
            elif event == "dm":
                pub, msg = data
                if msg.get("incoming"):
                    self._queue_msg(self._msg_head(RESP_CONTACT_MSG_RECV_V3, RESP_CONTACT_MSG_RECV, msg) +
                                    bytes.fromhex(pub)[:6] + bytes([self._hops(msg), TXT_TYPE_PLAIN]) +
                                    struct.pack("<I", int(msg.get("ts") or 0) & 0xFFFFFFFF) +
                                    (msg.get("text") or "").encode("utf-8"))
                elif msg.get("delivered") and id(msg) in self._acks and self.connected:
                    ack, sent = self._acks.pop(id(msg))
                    trip = max(0, self._ms() - sent) & 0xFFFFFFFF
                    self._write(bytes([PUSH_SEND_CONFIRMED]) + ack + struct.pack("<I", trip))
            elif event == "node" and self.connected:
                pub = data.get("pubkey")
                if not pub:
                    return
                c = self.m.get_contact(pub)
                if c is not None:
                    self._touch(pub)
                    self._write(bytes([PUSH_ADVERT]) + bytes.fromhex(pub))
                else:
                    self._write(contact_frame(PUSH_NEW_ADVERT, data, 0))
            elif event == "contacts" and data:
                self._touch(data)
        except Exception as e:
            print("MeshCore companion: event %s: %r" % (event, e))
