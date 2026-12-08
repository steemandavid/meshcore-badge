"""BLE transport for the companion protocol (F-CP-1): the Nordic UART service the MeshCore
firmware offers (src/helpers/esp32/SerialBLEInterface.cpp), one frame per write and per
notification.

  service  6E400001-B5A3-F393-E0A9-E50E24DCCA9E
  RX       6E400002-...  the app writes a command frame
  TX       6E400003-...  we notify an answer or push frame

Pairing as the firmware does it: a fixed 6-digit PIN that the badge shows and the phone types
(passkey entry, MITM, bonded). Bonds are kept in the app's store, so the phone stays paired
across a reboot of the badge.

As in the firmware, the RX characteristic needs an authenticated link, so the phone starts the
pairing on its first write. Commands that still arrive on a link without the PIN are ignored, a
link that is only encrypted (Just Works) is dropped, and so is a phone that has not paired 60 s
after connecting.

MicroPython 1.27 freezes the whole badge (USB included) on NimBLE's "repeat pairing": a phone
that forgot the badge pairs again while the badge still holds the old bond. MicroPython then
deletes the old bond from inside the stack's GAP callback (extmod/nimble/modbluetooth_nimble.c).
To avoid it, `_get_secret` never answers a lookup of a peer's keys by address: NimBLE then sees
no old bond, does not raise repeat pairing, and the new bond simply overwrites the old one.
Reconnecting with a bond still works: that looks up our own keys, and the peer's identity keys
are read by index. Verified on badge #2 with a bare script (2026-12-07).

Android connects from a resolvable private address (RPA) that changes about every 15 minutes,
and MicroPython's NimBLE does not resolve it to the identity address the bond is stored under:
our keys were not found, the encryption failed and the phone could not reconnect once its
address had changed (2026-12-08, the MeshCore app). `_get_secret` resolves an RPA itself with
the IRKs the phones gave at pairing (Core spec Vol 3 Part H 2.2.2, the "ah" function).

The IRQ handler only queues: frames are handled and sent on the manager's worker thread, in
`pump`, which is where the radio is driven too.
"""

try:
    import bluetooth
except ImportError:          # the desktop: the module loads, a transport cannot be made
    bluetooth = None
try:
    import cryptolib as _aes_mod
except ImportError:
    try:
        import ucryptolib as _aes_mod
    except ImportError:
        _aes_mod = None      # the desktop: tests give their own AES

_IRK_AT = 41                 # the peer IRK in a stored ble_store_value_sec (NimBLE 1.x layout)


def _aes_ecb(key, block):
    return _aes_mod.aes(key, 1).encrypt(block)


def rpa_matches(irk_stored, rpa_be, aes=None):
    """True when `rpa_be` (6 bytes, most significant first) was made with this IRK (as NimBLE
    stores it: least significant byte first). ah(k, prand) = e(k, 0..0 || prand) mod 2^24."""
    if len(rpa_be) != 6 or (rpa_be[0] & 0xC0) != 0x40:
        return False
    out = (aes or _aes_ecb)(bytes(reversed(bytes(irk_stored))), bytes(13) + bytes(rpa_be[:3]))
    return bytes(out[-3:]) == bytes(rpa_be[3:])

_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3
_IRQ_MTU_EXCHANGED = 21
_IRQ_ENCRYPTION_UPDATE = 28
_IRQ_GET_SECRET = 29
_IRQ_SET_SECRET = 30
_IRQ_PASSKEY_ACTION = 31

_FLAG_READ = 0x0002
_FLAG_WRITE_NO_RESPONSE = 0x0004
_FLAG_WRITE = 0x0008
_FLAG_NOTIFY = 0x0010
_FLAG_WRITE_ENCRYPTED = 0x1000
_FLAG_WRITE_AUTHENTICATED = 0x2000

_IO_DISPLAY_ONLY = 0
_SECRET_PEER = 2                 # BLE_STORE_OBJ_TYPE_PEER_SEC
_PASSKEY_ACTION_DISPLAY = 3

UART_UUID = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
_UART_UUID_LE = bytes(reversed(bytes.fromhex("6E400001B5A3F393E0A9E50E24DCCA9E")))

MAX_BONDS = 8
PAIR_TIMEOUT_MS = 60000


def _ticks():
    import time
    return time.ticks_ms()


def _ticks_diff(a, b):
    import time
    return time.ticks_diff(a, b)
BOND_STORE = "ble-bonds"


def _adv(name):
    """Advertising data: flags and the service UUID; the name goes in the scan response."""
    adv = bytes([2, 0x01, 0x06]) + bytes([17, 0x07]) + _UART_UUID_LE
    n = name.encode("utf-8")[:29]
    resp = bytes([len(n) + 1, 0x09]) + n
    return adv, resp


class BleTransport:
    def __init__(self, companion, name, pin, store=None):
        self.c = companion
        self.name = name
        self.pin = int(pin)
        self.store = store
        self.conn = None
        self.mtu = 23
        self.encrypted = False
        self.paired = False
        self._pending = None
        self._secrets = {}
        self._order = []               # keys of _secrets, oldest first (dicts keep no order)
        self._bonds_dirty = False
        self._kick = False
        self._conn_ms = 0
        self.refused = 0
        self._early = []        # writes that arrived just before the pairing was confirmed
        self._notes = []               # IRQ messages, printed by pump: no output inside the stack
        self._load_bonds()
        if bluetooth is None:
            raise OSError("no bluetooth on this platform")
        self.ble = bluetooth.BLE()
        self.ble.active(True)
        self.ble.config(gap_name=name[:29])
        self.ble.config(io=_IO_DISPLAY_ONLY, mitm=True, bond=True, le_secure=True)
        try:
            self.ble.config(mtu=256)
        except Exception:
            pass
        self.ble.irq(self._irq)
        ((self.tx, self.rx),) = self.ble.gatts_register_services((
            (bluetooth.UUID(UART_UUID), ((bluetooth.UUID(TX_UUID), _FLAG_READ | _FLAG_NOTIFY),
                                         (bluetooth.UUID(RX_UUID), _FLAG_WRITE | _FLAG_WRITE_NO_RESPONSE |
                                          _FLAG_WRITE_ENCRYPTED | _FLAG_WRITE_AUTHENTICATED))),))
        self.ble.gatts_set_buffer(self.rx, 256, False)
        self._advertise()

    def _advertise(self):
        """Also called from the IRQ (disconnect): no output, the note is printed by pump."""
        adv, resp = _adv(self.name)
        try:
            self.ble.gap_advertise(100000, adv_data=adv, resp_data=resp, connectable=True)
        except Exception as e:
            self._note("advertise failed: %r" % (e,))

    def stop(self):
        try:
            if self.conn is not None:
                self.ble.gap_disconnect(self.conn)
        except Exception:
            pass
        try:
            self.ble.gap_advertise(None)
            self.ble.irq(None)
            self.ble.active(False)
        except Exception as e:
            print("MeshCore BLE: stop:", repr(e))
        self.conn = None
        self.c.set_connected(False)

    def status(self):
        return {"connected": self.conn is not None, "paired": self.paired, "refused": self.refused,
                "mtu": self.mtu, "app": self.c.app_name if self.conn is not None else "",
                "peer": "%d:%s" % (self.peer[0], ":".join("%02x" % x for x in self.peer[1]))
                        if getattr(self, "peer", None) else ""}

    def _note(self, text):
        if len(self._notes) < 16:
            self._notes.append(text)

    # --- IRQ: short, only bookkeeping and queueing; never prints ---------------- #
    def _irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            self.conn = data[0]
            # the address the phone connects from: Android uses a random one that changes,
            # which has to resolve to the address of its bond (see status)
            self.peer = (data[1], bytes(data[2]))
            self.mtu = 23
            self.encrypted = self.paired = False
            self._pending = None
            self._kick = False
            self._early = []
            self._conn_ms = _ticks()
            self._note("phone connected")
        elif event == _IRQ_CENTRAL_DISCONNECT:
            self.conn = None
            self.encrypted = self.paired = False
            self._pending = None
            self._kick = False
            self.refused += len(self._early)   # never confirmed: never handled
            self._early = []
            self.c.set_connected(False)
            self._note("phone disconnected")
            self._advertise()
        elif event == _IRQ_GATTS_WRITE:
            conn, handle = data[0], data[1]
            if handle == self.rx:
                data = self.ble.gatts_read(self.rx)
                if self.paired:
                    self.c.feed(data)
                elif len(self._early) < 4:
                    # A bonded phone writes the moment the link is encrypted, and NimBLE can
                    # hand us that write before the ENCRYPTION_UPDATE event: held until the
                    # pairing is confirmed (the app's first command was lost, and it then
                    # waited forever for its answer). Dropped if it never is.
                    self._early.append(bytes(data))
                else:
                    self.refused += 1          # not paired with the PIN: ignored
        elif event == _IRQ_MTU_EXCHANGED:
            self.mtu = data[1]
        elif event == _IRQ_ENCRYPTION_UPDATE:
            conn, encrypted, authenticated, bonded, key_size = data
            self.encrypted = bool(encrypted)
            self.paired = bool(encrypted and authenticated)
            if self.paired:
                self.c.set_connected(True)
                early, self._early = self._early, []
                for frame in early:
                    self.c.feed(frame)
            elif encrypted:
                self._kick = True              # encrypted without the PIN: not ours
            self._note("encrypted=%s authenticated=%s bonded=%s" % (encrypted, authenticated, bonded))
        elif event == _IRQ_PASSKEY_ACTION:
            conn, action, passkey = data
            self._note("pairing, passkey action %d" % action)
            if action == _PASSKEY_ACTION_DISPLAY:
                self.ble.gap_passkey(conn, action, self.pin)
            else:
                self.ble.gap_passkey(conn, action, 0)     # not a pairing we offer
        elif event == _IRQ_SET_SECRET:
            sec_type, key, value = data
            return self._set_secret(sec_type, key, value)
        elif event == _IRQ_GET_SECRET:
            sec_type, index, key = data
            return self._get_secret(sec_type, index, key)

    # --- bonds ----------------------------------------------------------------------- #
    def _set_secret(self, sec_type, key, value):
        self._rpa_cache = None              # a new or removed bond: resolve again
        k = (sec_type, bytes(key))
        if k in self._secrets:
            self._order.remove(k)
        if value is None:
            self._secrets.pop(k, None)
        else:
            self._secrets[k] = bytes(value)
            self._order.append(k)          # newest last
            while len(self._order) > MAX_BONDS * 4:
                self._secrets.pop(self._order.pop(0), None)     # the longest-unused phone
        self._bonds_dirty = True       # written by pump: no file I/O inside the BLE stack
        return True

    def _get_secret(self, sec_type, index, key):
        if key is None:
            i = 0
            for k in self._order:              # a fixed order while NimBLE counts through
                if k[0] == sec_type:
                    if i == index:
                        return self._secrets.get(k)
                    i += 1
            return None
        if sec_type == _SECRET_PEER:
            return None            # no repeat pairing: see the module docstring
        key = bytes(key)
        found = self._secrets.get((sec_type, key))
        if found is None and len(key) == 7 and key[0] == 1:
            ident = self._resolve(key)
            if ident is not None:
                found = self._secrets.get((sec_type, ident))
        return found

    def _resolve(self, key):
        """The stored identity key (type + address, as NimBLE keys it) of a phone that
        connects from the resolvable private address in `key`, or None."""
        cache = getattr(self, "_rpa_cache", None)
        if cache is None:
            cache = self._rpa_cache = {}
        if key in cache:
            return cache[key]
        rpa_be = bytes(reversed(key[1:]))      # NimBLE keeps addresses least significant first
        ident = None
        try:
            for (t, k), v in self._secrets.items():
                if t == _SECRET_PEER and len(v) >= _IRK_AT + 16 and k != key:
                    if rpa_matches(v[_IRK_AT:_IRK_AT + 16], rpa_be, getattr(self, "_aes", None)):
                        ident = k
                        break
        except Exception:
            ident = None
        if len(cache) > 16:
            cache.clear()
        cache[key] = ident
        return ident

    def _load_bonds(self):
        if self.store is None:
            return
        try:
            for t, k, v in self.store.load(BOND_STORE, []) or []:
                key = (t, bytes.fromhex(k))
                if key not in self._secrets:
                    self._order.append(key)            # saved oldest first
                self._secrets[key] = bytes.fromhex(v)
        except Exception as e:
            print("MeshCore BLE: bonds not loaded:", repr(e))

    def _save_bonds(self):
        if self.store is None:
            return
        try:
            self.store.save(BOND_STORE, [[t, k.hex(), self._secrets[(t, k)].hex()]
                                         for (t, k) in self._order if (t, k) in self._secrets])
        except Exception as e:
            print("MeshCore BLE: bonds not saved:", repr(e))

    def forget_bonds(self):
        self._rpa_cache = None
        self._secrets = {}
        self._order = []
        if self.store is not None:
            try:
                self.store.remove(BOND_STORE)
            except Exception:
                pass

    # --- worker thread ----------------------------------------------------------------- #
    def pump(self):
        """Handle received commands and send what is waiting. True when it did something."""
        did = self.c.poll()
        while self._notes:
            print("MeshCore BLE:", self._notes.pop(0))
        conn = self.conn
        if conn is not None:
            if self._kick or (not self.paired and _ticks_diff(_ticks(), self._conn_ms) > PAIR_TIMEOUT_MS):
                print("MeshCore BLE: %s, disconnecting" % (
                    "paired without the PIN" if self._kick else "no pairing in time"))
                self._kick = False
                self._conn_ms = _ticks()
                try:
                    self.ble.gap_disconnect(conn)
                except Exception:
                    pass
                return True
        if self._bonds_dirty:
            self._bonds_dirty = False
            self._save_bonds()
        for _ in range(4):
            if self.conn is None or not self.paired:
                return did
            f = self._pending if self._pending is not None else self.c.take_out()
            if f is None:
                return did
            if len(f) > self.mtu - 3:
                print("MeshCore BLE: frame of %d bytes over MTU %d dropped" % (len(f), self.mtu))
                self._pending = None
                continue
            try:
                self.ble.gatts_notify(self.conn, self.tx, f)
                self._pending = None
                did = True
            except OSError:
                self._pending = f          # the stack is busy: try again next time
                return did
        return did
