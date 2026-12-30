# MeshCoreManager -- background MeshCore node/radio owner (singleton).
#
# Owns the shared SX1262 and runs passively in the background, independent of any UI, so
# the badge listens (and can send on public channels) even when no MeshCore screen is
# open.  Enabled by an app-local toggle (`service_enabled` pref): MeshCoreBootService starts
# it at boot when enabled, and the Me-tab switch turns it on/off live.  UI activities attach
# as a data source.
#
# Data model (all lvgl-free; UI subscribes via add_subscriber and marshals to LVGL):
#   - nodes     : neighbors/repeaters learned from ADVERT packets (UNVERIFIED -- Ed25519
#                 signatures are not checked; see mcbadge_advert.py)
#   - channels  : public group channels (default "Public" + user-added), Channel objects
#   - messages  : per-channel chat history (public group text, decoded)
#   - packets   : raw parsed-packet log (debug)
#
# Radio settings verified against MeshCore source. cr=5 (4/5) matches standard MeshCore
# nodes -- required for interop (both RX decode and TX being decodable by companion/repeater).

try:
    simulation_mode = False
    from machine import Pin
except Exception as e:
    print("MeshCoreManager: simulation mode (no machine.Pin): %s" % e)
    simulation_mode = True

from mcbadge_packet import (MeshCorePacket, make_header, encode_path_len,
                             ROUTE_TYPE_FLOOD, ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_GRP_TXT,
                             PAYLOAD_TYPE_ADVERT, PAYLOAD_TYPE_TXT_MSG, PAYLOAD_TYPE_PATH,
                             PAYLOAD_TYPE_ACK, PAYLOAD_TYPE_RESPONSE, PAYLOAD_TYPE_REQ,
                             PAYLOAD_TYPE_ANON_REQ, PAYLOAD_TYPE_TRACE,
                             PAYLOAD_TYPE_CONTROL)
from mcbadge_channel import decode_group_text, encode_group_text, PUBLIC_CHANNEL, Channel
import mcbadge_channel
from mcbadge_advert import (parse_advert, build_advert_appdata, advert_signed_message,
                             assemble_advert_payload, ADV_TYPE_CHAT, ADV_TYPE_SENSOR, ADV_TYPE_NAMES, ADV_TYPE_ROOM, ADV_TYPE_REPEATER,
                             contact_share_uri, channel_share_uri, parse_channel_uri,
                             normalize_channel_key)
# Import siblings at module load (while the app dir is on sys.path) and reference them by
# attribute later. A lazy `from mcbadge_crypto import ...` inside a function runs after the
# app dir has left sys.path and fails on MicroPython ("no module named ..."); an attribute
# access on the already-imported module cannot.
import mcbadge_crypto   # noqa: F401
import mcbadge_dm       # noqa: F401
import mcbadge_radio    # noqa: F401
import mcbadge_version  # noqa: F401
import mcbadge_settings  # noqa: F401
import mcbadge_presets   # noqa: F401
import mcbadge_store     # noqa: F401
import mcbadge_clock
import mcbadge_scope
import mcbadge_trace
import mcbadge_geo
import mcbadge_req      # noqa: F401
import mcbadge_rptcfg
import mcbadge_companion
import mcbadge_ble
import mcbadge_autoreply

# The radio parameters come from the settings (a MeshCore preset, or custom values; see
# mcbadge_presets). This is the default: EU/UK (Narrow), the MeshCore configuration used in
# Belgium, and what v0.6.0 had compiled in.
MESHCORE_RADIO = dict(
    freq=869.618, bw=62.5, sf=8,
    cr=8,   # 4/8 -- the MeshCore config used in Belgium (must match the local network)
    syncWord=0x12,
    preambleLength=16,
    implicit=False, crcOn=True,
    tcxoVoltage=3.0,
    useRegulatorLDO=False, blocking=True,
    currentLimit=140.0, power=22,
)

# Chat histories live in their own files under the app's prefs folder (one per conversation,
# written atomically), not in the preferences file. Tests point this at a temp folder.
HISTORY_DIR = None

class _MemoryPrefs:
    """In-memory stand-in for SharedPreferences where mpos is not available (desktop tests)."""

    def __init__(self):
        self.data = {}

    def get_int(self, k, d=None):
        return self.data.get(k, d)

    def get_bool(self, k, d=None):
        return self.data.get(k, d)

    def get_string(self, k, d=None):
        return self.data.get(k, d)

    def get_list(self, k, d=None):
        return self.data.get(k, d)

    def get_dict(self, k, d=None):
        return self.data.get(k, d)

    def edit(self):
        prefs = self

        class _Ed:
            def __getattr__(self, name):
                if not name.startswith("put_") and not name.startswith("remove_"):
                    raise AttributeError(name)

                def _put(key, value=None, *rest):
                    if name.startswith("remove_"):
                        prefs.data.pop(key, None)
                    else:
                        prefs.data[key] = value
                return _put

            def commit(self):
                return True
        return _Ed()


_FALLBACK_PREFS = None       # one shared in-memory store where mpos is unavailable (desktop)


def reset_desktop_prefs():
    """Tests: start from empty in-memory preferences, as a badge with no app data would. The
    default channel is not seeded there (the tests count channels)."""
    global _FALLBACK_PREFS
    _FALLBACK_PREFS = _MemoryPrefs()
    _FALLBACK_PREFS.data["channels_seeded"] = True
    _FALLBACK_PREFS.data["test_channel_seeded"] = True
_SHARED_PREFS = None         # the one SharedPreferences object of this app (see _prefs)


class _DummyLock:
    """No-op lock for desktop simulation / ports without _thread."""
    def acquire(self, *a):
        return True

    def release(self):
        pass


try:
    import _thread as _th
    _PREFS_LOCK = _th.allocate_lock()
except Exception:
    _PREFS_LOCK = _DummyLock()


class _PrefsEdit:
    """`with _PrefsEdit() as (prefs, ed):` one change of the preferences file, under a lock.

    MicroPythonOS's SharedPreferences writes the whole file from the object's own copy, and
    each Editor starts from a copy of that. Two threads that each changed their own copy lost
    one of the changes (a favourite, a server timestamp). All code now shares one object
    (_prefs) and changes it inside this lock: read what you change inside the block, through
    `prefs`, so it is current."""

    def __enter__(self):
        _PREFS_LOCK.acquire()
        try:
            self.prefs = MeshCoreManager._prefs()
            self.ed = self.prefs.edit()
        except Exception:
            _PREFS_LOCK.release()
            raise
        return self.prefs, self.ed

    def __exit__(self, typ, value, tb):
        try:
            if typ is None:
                self.ed.commit()
        finally:
            _PREFS_LOCK.release()
        return False


MAX_PACKETS = 100       # raw log cap
MAX_MESSAGES = 200      # per-conversation history cap (default of the max_messages setting)
MAX_TEXT_BYTES = 160    # the firmware's MAX_TEXT_LEN: a longer text can never be sent
HIST_FLUSH_MS = 5000    # channel histories are written at most this often (flash wear)
# A queued packet waits this long (at random in between) before it goes out. The node it
# answers has just transmitted itself and only starts listening again about 120 ms after that;
# an answer sent at once was on the air before the other side listened again. Measured between
# two badges: two of three DM acknowledgements in a row were sent like that, and missed. It
# also keeps two nodes that answer the same packet from answering in the same instant.
# The display and the LoRa chip share one SPI bus on the Fri3d 2026 badge, and the LoRa driver
# sends its bytes one SPI call at a time with the chip selected in between. MicroPythonOS starts
# a screen refresh whenever the VM checks for pending events, so one can start in the middle of
# such a transaction, on this very thread: the display's bytes then arrive at the LoRa chip as
# command or data bytes. That is what silences the chip (status 0x00) and leaves its RX timeout
# flag set; on a badge it happened every few minutes. So screen refreshes are stopped around
# every radio transaction, and a refresh that was already queued is given time to finish first.
# 12 ms removed every radio reset. 30 ms was measured too and did no better (8 latched RX
# timeout flags in 34 min against 4 in 48), so the remainder is not a queued refresh.
DISPLAY_SETTLE_MS = 12
TX_DELAY_MIN_MS = 250
TX_DELAY_MAX_MS = 500
LED_MS = 3000           # how long a message lights the LEDs
MAX_NODES = 100         # learned-companions cap (RAM; a busy camp adverts many badges)
# Resends. A byte-identical packet is useless: every node keeps a "seen" table of packet
# hashes, so repeaters refuse to re-flood it and the recipient drops it before it can even
# re-ack. MeshCore therefore keeps the MESSAGE identical (same text, so it is not a new
# message) and only varies the bit that feeds the packet hash: the 2-bit `attempt` counter
# in a DM's flags byte, and -- since group messages have neither an attempt field nor an ack
# -- the timestamp of a channel message ("mostly an extra blob to help make packet_hash
# unique", BaseChatMesh.cpp).
RETRY_AFTER_MS = 15000      # no ack (DM) / no repeater echo (channel) within this -> resend
DM_MAX_SENDS = 4            # attempts 0..3 -- MeshCore keeps the attempt in 2 bits
DM_MIN_SENDS = 1            # so "attempts" can be set from 1 to DM_MAX_SENDS
CH_MAX_SENDS = 3
SEEN_MAX = 256              # packet hashes and messages remembered against duplicates: on a busy
                           # camp mesh 64 let our own channel echo come back as a new message
TX_SILENT_HOLDS = 5         # how often a packet waits for a silent chip before it is dropped
MAX_TEXT_LEN = 150          # characters per message, the same limit as the official app


def check_text(text, sender=None):
    """None when a text can be sent, else the reason it cannot.

    150 characters is the limit the official app imposes; 160 bytes is what the firmware can
    encrypt (MAX_TEXT_LEN). Accented characters and emoji take more than one byte, so both
    are checked. A channel message (`sender` given) carries "sender: " in those 160 bytes,
    so a long name leaves less room: a longer text would not fit in one packet."""
    text = (text or "").strip()
    if not text:
        return "empty message"
    if len(text) > MAX_TEXT_LEN:
        return "%d characters max" % MAX_TEXT_LEN
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        return "%d bytes max (accented characters and emoji count double)" % MAX_TEXT_BYTES
    if sender is not None:
        room = mcbadge_channel.group_text_room(sender)
        if len(text.encode("utf-8")) > room:
            return "%d bytes max on a channel with your name" % max(0, room)
    return None


def plan_retry(rec, max_sends=DM_MAX_SENDS):
    """What to do with a DM that was not acked in time: ("resend", reset_path) or ("give_up", False).

    A DM goes through at most two rounds of `max_sends` attempts:

      * flood   -- there is no route to the contact yet, or the direct route was given up on;
      * direct  -- the contact returned a path (PATH-return), so later attempts take it.

    While a direct attempt still has attempts left, the route is kept: a lost packet is far more
    common than a dead route, and a direct resend costs one hop's airtime against a flood's.
    Only when the LAST direct attempt is not acked is the route declared dead: it is cleared and
    the message goes back to flooding for a second round. When the last attempt of a flood
    round fails, the message is failed. (v0.6.0 cleared the route after one single miss.)
    """
    limit = max(1, min(max_sends, DM_MAX_SENDS))
    if rec["attempt"] + 1 < limit:
        return ("resend", False)
    if rec.get("direct"):
        return ("resend", True)
    return ("give_up", False)

# Radio re-init rate limit. Doubles per consecutive failure, resets once RX is healthy --
# see _attempt_reinit for why an unrecoverable radio must go quiet rather than keep resetting.
REINIT_BACKOFF_MS = 5000
REINIT_BACKOFF_MAX_MS = 60000

# Seeded into every fresh install alongside "Public" -- a hashtag channel, so there is no key
# to hand out: everyone who knows the name derives the same one. Removable like any other.
DEFAULT_CHANNEL = "fri3dcamp"
# Also seeded once, on fresh installs and on badges that were installed before: the channel
# where the badge answers test messages (mcbadge_autoreply.CHANNEL).
TEST_CHANNEL = "test"

# Set by the UI module (meshcore.py): INTENT_FACTORY(kind, key) -> Intent, or None. A
# notification carries it so that tapping it opens the conversation it is about. The manager
# used to try "from mcbadge import DMChatActivity" here, which on the badge imported a second
# copy of the whole UI module at best, and failed at worst.
INTENT_FACTORY = None

MESHCORE_APP = "be.steeman.meshcore"
NICKNAME_PREFS = MESHCORE_APP
WIFI_CATCHUP_AFTER_S = 30   # the OS's own auto-connect had its chance by then
WIFI_CATCHUP_TRIES = 5

# Marks that the one-time "coprocessor too old -> radio service off" migration has run, so
# it cannot fire twice and override a user who re-enables the service deliberately.
COMPAT_AUTODISABLE_PREF = "compat_autodisabled"


BLE_START_AFTER_S = 30   # the phone app link starts this long after boot at the earliest
# Bluetooth takes about 60 KB of internal RAM when it starts, and when it runs short there
# the badge resets instead of raising an error. Right after boot about 64 KB is free, a
# minute later 72 KB: start only with this much free.
BLE_MIN_INTERNAL_FREE = 70000


class MeshCoreManager:

    _instance = None
    _identity_cache = None       # (pub, prv); set again in __init__

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self):
        self._radio = None
        self._radio_ready = False   # True only after a full, successful bring-up
        self._running = False
        self._rf_sw = None
        # Serialises all radio SPI (RX poll + TX) across the worker and UI threads. Both
        # talk to the SX1262 over SPI bus 2 (shared with the LCD DMA); without this, a TX
        # from a UI thread could overlap the worker's RX poll and wedge the radio.
        try:
            import _thread
            self._radio_lock = _thread.allocate_lock()
        except Exception:
            self._radio_lock = _DummyLock()
        self._subscribers = []
        self._companion = None          # the phone app link (F-CP-1), made on the worker
        self._ble = None
        self._ble_failed = False
        self._ble_low_memory = False
        self._wifi_held = False     # we hold MicroPythonOS's WiFi busy flag (phone link on)
        self._wifi_catchup = [WIFI_CATCHUP_AFTER_S, 0]   # [next try (uptime s), tries]; None = done
        self._wifi_wait = False     # the link waits: WiFi is busy with something right now
        self._ble_mem_note_ms = None
        self._jobs = []                 # work that found no thread of its own (_spawn)
        self._sim_started = False
        self._rx_queue = []                      # (raw, rssi, snr) awaiting processing
        self._tx_queue = []                      # (raw packet, earliest ticks_ms) awaiting transmit
        self._tx_silent = False                  # the last _transmit found the chip silent
        self._tx_holds = 0                       # times the head packet waited for a silent chip
        self._worker_running = False
        self._last_rx_check_ms = 0               # RX watchdog: last chip-mode check
        self._last_reinit_ms = None              # RX watchdog: last full re-init (rate limit)
        self._reinit_backoff_ms = REINIT_BACKOFF_MS   # grows while re-inits keep failing
        self._rx_bad = 0                         # consecutive not-in-RX watchdog checks
        self._count = 0
        self._seq = 0
        self._packets = []                       # raw log strings, most-recent-first
        self._nodes = {}                         # pubkey_hex -> node dict
        self._seen = []                          # recent packet hashes (dedup, FIFO)
        self._seen_set = set()
        self._channels = [PUBLIC_CHANNEL]        # Channel objects
        self._messages = {PUBLIC_CHANNEL.name: []}   # channel name -> [msg dicts]
        self._dm_messages = {}                   # contact pubkey_hex -> [msg dicts] (persisted)
        self._contacts = {}                      # contact pubkey_hex -> contact dict (persisted)
        self._pending_acks = {}                  # ack_hex -> (pubkey_hex, msg) for sent DMs
        self._pending_order = []                 # ack_hex FIFO, to cap _pending_acks
        self._retries = []                       # unconfirmed sends awaiting an ack/echo
        self._repeater_heard = False             # heard a packet that travelled via a repeater
        self._recent = {}                        # (msg key) -> timestamp, to spot resends
        self._recent_order = []                  # key FIFO, to cap _recent
        self._auto_replies = []                  # answers to test messages, waiting to go out
        self._auto_reply_last = {}               # (chat, sender) -> ms of its last answer
        self._auto_reply_sent_ms = None          # when the last answer went out
        self._keygen_running = False             # a first-run keygen thread is working
        self._bringup_in_progress = False        # guard: one radio bring-up thread at a time
        self._bringup_again = False             # settings changed during a bring-up: redo it
        self._secrets_thread_running = False     # guard: one contact-secret precompute thread
        self._dirty_history = set()              # contact pubkey_hex with unsaved DM history
        self._unread = {}                        # channel name / contact pubkey_hex -> unread count
        # --- status/diagnostics (stashed by the worker so the UI never does raw radio SPI) ---
        self._last_status_byte = None            # last SX1262 GetStatus byte (worker-read)
        self._last_rx_ms = None                  # ticks_ms of the last received packet
        self._last_tx_ms = None                  # ticks_ms of the last transmit
        self._tx_count = 0                        # packets transmitted this session
        self._reinit_count = 0                    # radio re-inits (wedge recoveries)
        self._ch32_reset_count = 0                # CH32 expander LoRa resets attempted
        self._ch32_reset_fail_count = 0           # ... of which the readback did not confirm
        self._compat_autodisabled = False         # service was force-disabled this boot
        self._spi_glitches = 0                   # failed status reads that were not a wedge
        self._rf_switch_fixes = 0                # times the antenna switch was found off RX
        self._silent_tx = 0                      # transmits refused because the chip was silent
        self._rx_timeouts = 0                    # RX timeout flags found latched, and cleared
        self._display_paused = False             # screen refreshes are stopped by us right now
        self._managed = {}                       # servers we logged in to: pubkey_hex -> dict
        self._dirty_channels = set()              # channel names with unsaved history
        self._last_hist_flush_ms = 0              # rate limit for channel-history writes
        self._last_advert_ms = None               # last (manual or automatic) advert
        self._advert_thread_running = False       # guard: one advert signer at a time
        self._identity_cache = None              # (pub, prv) once read from the preferences
        self._store = mcbadge_store.Store(self._history_dir())
        self._load_channels()
        self._seed_default_channels()
        self._load_contacts()
        self._settings = mcbadge_settings.Settings(self._prefs(), lock=_PREFS_LOCK)
        self._clock = mcbadge_clock.Clock()   # the real time, learned from adverts
        self._next_retention_ms = None         # when apply_retention() last ran (ticks)
        self._load_channel_histories()
        try:
            self.apply_retention()
        except Exception as e:                   # bad stored data must not stop the app
            print("MeshCore: retention at start-up:", repr(e))

    # --- settings ------------------------------------------------------------ #
    @staticmethod
    def _prefs():
        """The app's preferences: one object for the whole app, read from flash once. Reads
        are dictionary lookups; changes go through _PrefsEdit."""
        global _SHARED_PREFS
        if _SHARED_PREFS is not None:
            return _SHARED_PREFS
        try:
            from mpos import SharedPreferences
            _SHARED_PREFS = SharedPreferences(NICKNAME_PREFS)
            return _SHARED_PREFS
        except Exception:
            global _FALLBACK_PREFS
            if _FALLBACK_PREFS is None:
                _FALLBACK_PREFS = _MemoryPrefs()
            return _FALLBACK_PREFS

    @staticmethod
    def _history_dir():
        if HISTORY_DIR:
            return HISTORY_DIR
        try:
            appdir = getattr(MeshCoreManager._prefs(), "appdir", "")
            if appdir:
                return "%s/history" % str(appdir).rstrip("/")
        except Exception:
            pass
        return "/tmp/meshcore-badge-history"

    def get_setting(self, name):
        return self._settings.get(name)

    RADIO_SETTINGS = ("preset", "custom_radio", "tx_power")   # changing one re-tunes the radio

    def set_radio_params(self, freq_mhz, bw_khz, sf, cr):
        """Tune to these LoRa parameters (the phone app's radio settings). A preset with the
        same values is selected by name, else they become the custom configuration. Nothing
        changes (no radio restart) when they are what is in use. Returns (ok, err)."""
        bw = mcbadge_presets.nearest_bandwidth(float(bw_khz))
        if bw is None:
            return (False, "unsupported bandwidth %s kHz" % bw_khz)
        radio = {"freq": round(float(freq_mhz), 3), "sf": int(sf), "bw": bw, "cr": int(cr)}
        ok, err = mcbadge_presets.check_radio(radio)
        if not ok:
            return (False, err)
        current = self.get_setting("preset")
        title = mcbadge_presets.matching_preset(radio, prefer=current)
        if title is not None:
            if title == current:
                return (True, None)
            return self.set_setting("preset", title)
        now = self._settings.radio()
        if current is None and all(now.get(k) == radio[k] for k in radio):
            return (True, None)
        ok, err = self.set_setting("custom_radio", radio)
        if not ok:
            return (ok, err)
        return self.set_setting("preset", None)

    def check_setting(self, name, value):
        """The reason a value would be refused, or None (nothing is saved)."""
        return self._settings.check(name, value)

    def set_setting(self, name, value):
        """Validate and store a setting. Returns (ok, err). A radio setting is applied live."""
        ok, err = self._settings.set(name, value)
        if ok:
            self._notify("settings", name)
            if name in self.RADIO_SETTINGS and self._running and not simulation_mode:
                self.restart()          # bring-up reads the new parameters
        return (ok, err)

    def radio_info(self):
        """What the radio is (to be) configured with: {"preset", "description", "power"}."""
        r = self._settings.radio()
        title = self.get_setting("preset")
        return {"preset": title, "custom": title is None,
                "description": mcbadge_presets.describe(r), "power": r.get("power")}

    def radio(self):
        """The radio parameters in use as a dict {"freq", "sf", "bw", "cr", "power"}."""
        return self._settings.radio()

    def send_problem(self):
        """None when a message can be sent now, else the reason it cannot (for the UI)."""
        return self._tx_ready()

    def _tx_ready(self):
        """None when a message can be queued for the radio, else why not."""
        if simulation_mode:
            return None
        if not self._running:
            return "the radio service is off"
        if self._radio is None and not self._bringup_in_progress:
            return "the radio is not ready"
        return None

    def _dm_attempts(self):
        return self._settings.get("dm_attempts")

    def _retry_after_ms(self):
        return self._settings.get("retry_after_s") * 1000

    def _max_messages(self):
        return self._settings.get("max_messages")

    def _radio_kwargs(self):
        return mcbadge_presets.radio_kwargs(self._settings.radio())

    def get_quick_messages(self):
        return list(self.get_setting("quick_messages"))

    def set_quick_messages(self, items):
        return self.set_setting("quick_messages", items)

    @staticmethod
    def _on_ui_thread(fn):
        """Run fn() on the LVGL thread (where the LEDs and the screen are touched)."""
        try:
            import lvgl as lv
            lv.async_call(lambda _p: fn(), None)
        except Exception:
            fn()

    LED_COLORS = {"dm": (0, 200, 0), "channel": (0, 90, 220), "room": (160, 0, 200)}

    def _flash_leds(self, kind):
        """Light the badge's LEDs for a few seconds in the colour of the message kind. Like the
        system notification, only when the app is not in front: on our own screen the chat
        already shows the message."""
        if not self.get_setting("led_notify"):
            return
        try:
            from mpos import LightsManager, get_foreground_app
            if get_foreground_app() == MESHCORE_APP or not LightsManager.is_available():
                return
            rgb = self.LED_COLORS.get(kind, self.LED_COLORS["channel"])

            def _off():
                try:
                    LightsManager.clear()
                    LightsManager.write()
                except Exception:
                    pass

            def _on():
                try:
                    LightsManager.set_all(*rgb)
                    LightsManager.write()
                    import lvgl as lv
                    lv.timer_create(lambda t: _off(), LED_MS, None).set_repeat_count(1)
                except Exception as e:
                    print("MeshCore: led error:", repr(e))
                    _off()
            self._on_ui_thread(_on)
        except Exception as e:
            print("MeshCore: led notify unavailable:", repr(e))

    # --- conversations (the Chats tab) --------------------------------------- #
    @staticmethod
    def _last_line(msgs, fallback_title):
        """(last_ts, text, incoming) of the newest message, or (0, "", False)."""
        if not msgs:
            return (0, "", False)
        m = msgs[-1]
        who = m.get("sender") or ("me" if not m.get("incoming") else "?")
        return (m.get("ts") or 0, "%s: %s" % (who, m.get("text", "")), bool(m.get("incoming")))

    def get_conversations(self):
        """Every channel and every contact with a chat, newest message first, for the Chats tab:
        [{"key", "title", "kind", "unread", "last_ts", "last_text", "last_incoming"}].

        A conversation without messages sorts after all the ones that have any, by name."""
        out = []
        for name in self._messages:
            if self.get_channel(name) is None:
                continue
            ts, text, incoming = self._last_line(self._messages[name], name)
            out.append({"key": name, "title": name, "kind": "channel",
                        "unread": self.get_unread(name), "last_ts": ts, "last_text": text,
                        "last_incoming": incoming})
        for pub, c in self._contacts.items():
            ts, text, incoming = self._last_line(self._dm_messages.get(pub, []), c.get("name"))
            out.append({"key": pub, "title": c.get("name") or pub[:2], "kind": "dm",
                        "unread": self.get_unread(pub), "last_ts": ts, "last_text": text,
                        "last_incoming": incoming})
        if self.get_setting("chats_sort") == "name":
            out.sort(key=lambda c: c["title"].lower())
        else:
            out.sort(key=lambda c: (-(c["last_ts"] or 0), c["title"]))
        return out

    def mark_all_read(self):
        """Clear the unread count of every conversation."""
        for key in list(self._unread):
            self.clear_unread(key)

    def is_running(self):
        return self._running

    # --- status / diagnostics ---------------------------------------------- #
    @staticmethod
    def _now_ms():
        import time
        try:
            return time.ticks_ms()
        except AttributeError:
            return int(time.time() * 1000)

    def _ms_since(self, t):
        if t is None:
            return None
        import time
        now = self._now_ms()
        try:
            return time.ticks_diff(now, t)
        except AttributeError:
            return now - t

    _MODE_NAMES = {0x20: "standby", 0x30: "standby", 0x40: "tuning",
                   0x50: "listening", 0x60: "transmitting"}

    def radio_status(self):
        """lvgl-free status snapshot for the Me-tab diagnostics. Reads only fields the worker
        stashed -- NEVER touches the radio SPI here (unlocked SPI from the UI wedges the chip)."""
        st = self._last_status_byte
        mode = None
        if st is not None:
            mode = self._MODE_NAMES.get(st & 0x70, "stuck")   # 0x00/unknown -> stuck
        return {
            "enabled": self.is_service_enabled(),
            "running": self._running,
            "ready": self._radio_ready,
            "recovering": self._bringup_in_progress,
            "mode": mode,
            "rx_count": self._count,
            "last_rx_ms": self._ms_since(self._last_rx_ms),
            "tx_count": self._tx_count,
            "last_tx_ms": self._ms_since(self._last_tx_ms),
            "tx_pending": len(self._tx_queue),
            "reinits": self._reinit_count,
            "ch32_resets": self._ch32_reset_count,
            "ch32_reset_fails": self._ch32_reset_fail_count,
            "spi_glitches": self._spi_glitches,
            "rf_switch_fixes": self._rf_switch_fixes,
            "silent_tx": self._silent_tx,
            "rx_timeouts": self._rx_timeouts,
            "nodes": len(self._nodes),
            "contacts": len(self._contacts),
        }

    @staticmethod
    def coprocessor_status():
        """(version_tuple_or_None, supported_bool) for the CH32 coprocessor.

        Only meaningful on the fri3d_2026 badge: it is the only board with this coprocessor,
        and it is the only board whose LoRa reset line runs through it.  Anywhere else --
        other hardware, desktop simulation -- there is nothing to check and nothing to warn
        about, so report supported.

        See mcbadge_version for what the minimum is and why.
        """
        try:
            from mpos import DeviceInfo
            if DeviceInfo.hardware_id != "fri3d_2026":
                return (None, True)
        except Exception:
            return (None, True)
        try:
            import mpos
            exp = getattr(mpos, "io_expander", None)
            if exp is None:
                return (None, True)   # no expander exposed -> nothing we can or should judge
            version = tuple(exp.version)
        except Exception as e:
            # An I2C read that throws is itself a bad sign, but "could not read" is not
            # "too old" -- do not nag on evidence we do not have.
            print("MeshCoreManager: could not read coprocessor version:", repr(e))
            return (None, True)
        return (version, mcbadge_version.at_least(version, mcbadge_version.MIN_CH32_FW))

    def apply_compat_autodisable(self):
        """Once, on a badge whose coprocessor is too old: turn the radio service off.

        Someone who enabled the service on an earlier version keeps that setting across an
        app update (AppManager.install_mpk replaces apps/<name> but never touches prefs/ --
        only uninstall does), so without this they would go on running the radio, and its
        CH32 reset path, on firmware that can black-screen the badge.  The boot service
        starts headless with no UI, so a dialog cannot cover that case; the pref has to be
        the thing that changes.

        Exactly once, tracked by its own pref.  After that the toggle is the user's again:
        re-enabling it on old firmware is an informed choice (they have seen the dialog) and
        must not be silently undone on every launch.  The flag is only ever set on a badge
        that is actually unsupported, so supported badges are never marked and never touched.

        Returns True if the service was turned off, either now or earlier this boot.
        """
        if self._compat_autodisabled:
            return True
        try:
            prefs = self._prefs()
            if prefs.get_bool(COMPAT_AUTODISABLE_PREF, False):
                return False        # already applied once; the user's choice stands now
        except Exception as e:
            print("MeshCoreManager: compat autodisable pref read failed:", repr(e))
            return False

        version, supported = self.coprocessor_status()
        if supported:
            return False            # includes non-fri3d hardware and unreadable versions

        was_enabled = self.is_service_enabled()
        try:
            with _PrefsEdit() as (_, ed):
                if was_enabled:
                    ed.put_bool("service_enabled", False)
                ed.put_bool(COMPAT_AUTODISABLE_PREF, True)
        except Exception as e:
            print("MeshCoreManager: compat autodisable write failed:", repr(e))
            return False

        if was_enabled:
            self._compat_autodisabled = True
            print("MeshCoreManager: radio service turned OFF -- coprocessor firmware %s is "
                  "below %s (see MicroPythonOS#224)"
                  % (mcbadge_version.format_version(version),
                     mcbadge_version.format_version(mcbadge_version.MIN_CH32_FW)))
        return was_enabled

    def was_compat_autodisabled(self):
        """True if apply_compat_autodisable turned the service off during this badge boot."""
        return self._compat_autodisabled

    # --- background-service enable toggle (app-local pref, live) ------------ #
    def is_service_enabled(self):
        """Whether the MeshCore radio service should run (persisted, default off)."""
        try:
            return self._prefs().get_bool("service_enabled", False)
        except Exception:
            return False

    def set_service_enabled(self, on):
        """Persist the toggle and start/stop the radio live (no reboot needed)."""
        on = bool(on)
        try:
            with _PrefsEdit() as (_, ed):
                ed.put_bool("service_enabled", on)
        except Exception as e:
            print("MeshCore: set_service_enabled error:", repr(e))
        if on:
            self.start()
        else:
            self.stop()
        self._notify("service", on)

    def nickname(self):
        try:
            n = self._prefs().get_string("nickname", "")
            if n:
                return n
        except Exception:
            pass
        return self.default_nickname()

    def default_nickname(self):
        """badge_<first 4 hex of the public key>, so two badges are never the same node name.

        The public key is already the node's identity, so its first bytes are as good a
        unique tag as any -- and 'badge_d5e4' matches the node id you see on the air (the
        first byte of that same key)."""
        pub, _ = self.get_identity()
        if pub is None:
            return "badge"
        return "badge_%s" % pub.hex()[:4]

    def set_nickname(self, name):
        name = (name or "").strip()
        if not name:
            return False
        try:
            with _PrefsEdit() as (_, ed):
                ed.put_string("nickname", name)
            return True
        except Exception as e:
            print("MeshCore: set_nickname error:", repr(e))
            return False

    # --- identity (Ed25519 keypair) ---------------------------------------- #
    def get_identity(self):
        """Return (pubkey32, prv64) for this node, or (None, None) if not generated."""
        ident = self._identity_cache
        if ident is not None:
            return ident               # asked for every packet: no hex decoding each time
        try:
            import binascii
            p = self._prefs()
            pub = p.get_string("identity_pub", "")
            prv = p.get_string("identity_prv", "")
            if pub and prv:
                # MicroPython's unhexlify needs bytes (CPython also accepts str)
                ident = (binascii.unhexlify(pub.encode()), binascii.unhexlify(prv.encode()))
                self._identity_cache = ident
                return ident
        except Exception as e:
            print("MeshCore: get_identity error:", repr(e))
        return None, None

    def has_identity(self):
        return self.get_identity()[0] is not None

    def node_id(self):
        """The node's 1-byte routing id = first byte of the public key, or None."""
        pub, _ = self.get_identity()
        return pub[0] if pub else None

    def generate_identity(self):
        """Generate + persist a new MeshCore Ed25519 keypair.

        SLOW (pure-Python scalar mult -- seconds on the badge); call off the UI thread.
        Returns the 32-byte public key, or None on failure.
        """
        try:
            pub, prv = mcbadge_crypto.generate_keypair()
        except Exception as e:
            print("MeshCore: keygen failed:", repr(e))
            return None
        try:
            import binascii
            with _PrefsEdit() as (_, ed):
                ed.put_string("identity_pub", binascii.hexlify(pub).decode())
                ed.put_string("identity_prv", binascii.hexlify(prv).decode())
            self._identity_cache = None
            print("MeshCore: identity generated, node id 0x%02x" % pub[0])
        except Exception as e:
            print("MeshCore: save identity error:", repr(e))
        self._name_from_identity(pub)
        self._identity_changed()
        self._notify("identity", pub)
        return pub

    def _identity_changed(self):
        """Forget everything derived from the old private key: the shared secrets cached on
        contacts and nodes, logins to servers, and sends still waiting for an ack. Without this
        an imported identity kept encrypting with the old secrets until a reboot."""
        for table in (self._contacts, self._nodes):
            for node in list(table.values()):
                if "secret" in node:
                    node["secret"] = None
        self._managed = {}
        for rec in list(self._retries):
            if rec.get("kind") == "dm":
                self._give_up(rec)
        self._pending_acks = {}
        self._spawn_secret_precompute()

    def _name_from_identity(self, pub):
        """Give an unnamed node a name derived from its brand-new key (badge_d5e4)."""
        try:
            current = self._prefs().get_string("nickname", "")
        except Exception:
            current = ""
        if current and current != "badge":      # the user picked a name -- leave it alone
            return
        name = "badge_%s" % pub.hex()[:4]
        if self.set_nickname(name):
            print("MeshCore: node named %s" % name)
            self._notify("nickname", name)

    def is_keygen_running(self):
        return self._keygen_running

    def ensure_identity(self):
        """First start with no keypair -> generate one (and a name from it) in the background.

        Pure-Python Ed25519 keygen takes seconds, so it must not block the caller: start()
        is called from the boot service and from the app, and both should just carry on."""
        if self._keygen_running or self.has_identity():
            return False
        self._keygen_running = True
        print("MeshCore: no identity yet -- generating one (first start)")
        try:
            import _thread
            try:
                from mpos import TaskManager
                _thread.stack_size(TaskManager.good_stack_size())
            except Exception:
                pass
            _thread.start_new_thread(self._keygen_thread, ())
        except Exception as e:
            print("MeshCore: could not start keygen thread:", repr(e))
            self._keygen_thread()
        return True

    def _keygen_thread(self):
        try:
            self.generate_identity()
        finally:
            self._keygen_running = False

    def contact_uri(self):
        """meshcore:// contact card for this node, to render as a QR. None if no identity."""
        pub, _ = self.get_identity()
        if pub is None:
            return None
        try:
            import binascii
            return contact_share_uri(self.nickname(), binascii.hexlify(pub).decode(),
                                     ADV_TYPE_CHAT)
        except Exception as e:
            print("MeshCore: contact_uri error:", repr(e))
            return None

    def backup_identity_to_sd(self, name="meshcore_identity.json"):
        """Write the identity (name + keys, hex) to the SD card. Returns (ok, info)."""
        return self._sd_operation(lambda: self._write_identity_to_sd(name))

    def _write_identity_to_sd(self, name):
        pub, prv = self.get_identity()
        if pub is None:
            return (False, "no identity to back up")
        try:
            import binascii
            import ujson
            path = "%s/%s" % (self._mount_sd(), name)
            data = {
                "name": self.nickname(),
                "node_id": "%02x" % pub[0],
                "public_key": binascii.hexlify(pub).decode(),
                "private_key": binascii.hexlify(prv).decode(),
            }
            mcbadge_store.atomic_write(path, ujson.dumps(data))
            print("MeshCore: identity backed up to", path)
            return (True, path)
        except Exception as e:
            print("MeshCore: SD backup error:", repr(e))
            return (False, str(e))

    # --- advertising -------------------------------------------------------- #
    def advertise(self, flood=True):
        """Build, Ed25519-sign, and send a self-advert so peers learn our identity/name: flooded
        through the repeaters, or zero-hop (only the nodes that hear the badge itself: the
        firmware's sendZeroHop, a direct packet with an empty path).

        Requires an identity.  Signing is slow (~2s) but done before touching the radio,
        so RX stays up during it.  Returns (ok, err).
        """
        import time
        pub, prv = self.get_identity()
        if pub is None:
            return (False, "no identity -- generate one first")
        try:
            ts = self.now_s() or mcbadge_clock.wall_s()
            pos = self.position() if self.get_setting("advert_position") else None
            app_data = build_advert_appdata(ADV_TYPE_CHAT, self.nickname(),
                                            lat=pos[0] if pos else None,
                                            lon=pos[1] if pos else None)
            message = advert_signed_message(pub, ts, app_data)
            signature = mcbadge_crypto.sign(prv, message)     # ~2s, radio still receiving
            payload = assemble_advert_payload(pub, ts, signature, app_data)
        except Exception as e:
            print("MeshCore: advert build failed:", repr(e))
            return (False, str(e))
        if simulation_mode:
            print("MeshCore: SIM advertise (id 0x%02x, %s)" % (pub[0], self.nickname()))
            return (True, None)
        if self._radio is None:
            return (False, "radio not ready")
        route = ROUTE_TYPE_FLOOD if flood else ROUTE_TYPE_DIRECT
        pkt = MeshCorePacket(make_header(route, PAYLOAD_TYPE_ADVERT),
                             self._flood_len() if flood else encode_path_len(0), b"", payload)
        try:
            self._remember(pkt.packet_hash())  # ignore the repeater's echo of our advert
        except Exception:
            pass
        self._enqueue_tx(pkt.to_bytes())   # the worker flushes it in the next RX gap
        if flood:
            self._last_advert_ms = self._now_ms()
        print("MeshCore: %s advert queued (id 0x%02x, name '%s')"
              % ("flood" if flood else "zero-hop", pub[0], self.nickname()))
        return (True, None)

    def _maybe_auto_advert(self):
        """Flood an advert every auto_advert_h hours (off when 0), from the worker's idle time.

        Ed25519 signing takes ~1.7s on the badge, so it runs in its own thread and the radio
        keeps receiving meanwhile. The first one of a boot goes out a minute after the service
        starts, so that a badge that is switched on advertises itself without a tap."""
        hours = self.get_setting("auto_advert_h")
        if (not hours or simulation_mode or self._advert_thread_running
                or not self._radio_ready or not self.has_identity()):
            return
        now = self._now_ms()
        if self._last_advert_ms is None:
            self._last_advert_ms = now - hours * 3600000 + 60000
        if self._ms_since(self._last_advert_ms) < hours * 3600000:
            return
        self._last_advert_ms = now
        self._advert_thread_running = True
        self._spawn(self._auto_advert_thread, (), "auto-advert")

    def _auto_advert_thread(self):
        try:
            print("MeshCore: auto-advert ->", self.advertise())
        except Exception as e:
            print("MeshCore: auto-advert failed:", repr(e))
        finally:
            self._advert_thread_running = False

    # Adverts go out on request ("Advertise now", flood or zero-hop, or the phone app) and,
    # when auto_advert_h is set, by _maybe_auto_advert (never more often than every 3 h, NF-6).
    # Signing runs in its own thread, so the worker keeps receiving meanwhile.

    # --- channel management ------------------------------------------------- #
    def _load_channels(self):
        try:
            saved = self._prefs().get_list("channels", []) or []
        except Exception as e:
            print("MeshCore: load channels error:", repr(e))
            saved = []
        for entry in saved:
            try:
                name = entry.get("name")
                psk = entry.get("psk")
                if name and psk and self.get_channel(name) is None:
                    self._channels.append(Channel.from_psk_base64(name, psk))
                    self._messages.setdefault(name, [])
            except Exception as e:
                print("MeshCore: skipping bad saved channel %r: %s" % (entry, e))

    def _seed_default_channels(self):
        """First run: join #fri3dcamp, so every badge is on the camp channel out of the box.

        Guarded by a flag rather than "is it missing?", so that deleting it makes it stay
        deleted instead of coming back on the next boot."""
        self._seed_test_channel()
        try:
            p = self._prefs()
            if p.get_bool("channels_seeded", False):
                return
        except Exception as e:
            print("MeshCore: seed check error:", repr(e))
            return
        if self.get_channel("#" + DEFAULT_CHANNEL) is None:
            ch = Channel.from_hashtag_name(DEFAULT_CHANNEL)
            self._channels.append(ch)
            self._messages.setdefault(ch.name, [])
            self._save_channels()
            print("MeshCore: joined #%s (default channel)" % DEFAULT_CHANNEL)
        try:
            with _PrefsEdit() as (_, ed):
                ed.put_bool("channels_seeded", True)
        except Exception as e:
            print("MeshCore: seed flag error:", repr(e))

    def _seed_test_channel(self):
        """Join #test once (flag "test_channel_seeded"), so a badge answers tests there. Deleting
        it keeps it deleted."""
        try:
            if self._prefs().get_bool("test_channel_seeded", False):
                return
            if self.get_channel("#" + TEST_CHANNEL) is None:
                ch = Channel.from_hashtag_name(TEST_CHANNEL)
                self._channels.append(ch)
                self._messages.setdefault(ch.name, [])
                self._save_channels()
                print("MeshCore: joined #%s (test answers)" % TEST_CHANNEL)
            with _PrefsEdit() as (_, ed):
                ed.put_bool("test_channel_seeded", True)
        except Exception as e:
            print("MeshCore: seed test channel error:", repr(e))

    def channel_kind(self, name):
        ch = self.get_channel(name)
        return ch.kind if ch is not None else "hashtag"

    def _save_channels(self):
        try:
            custom = [{"name": c.name, "psk": c.psk_b64}
                      for c in self._channels
                      if c.name != PUBLIC_CHANNEL.name and c.psk_b64]
            with _PrefsEdit() as (_, ed):
                ed.put_list("channels", custom)
        except Exception as e:
            print("MeshCore: save channels error:", repr(e))

    def _load_channel_histories(self):
        for name in self._messages:
            saved = self._store.load("ch-" + name, [])
            self._messages[name] = [m for m in saved if isinstance(m, dict) and "text" in m] \
                if isinstance(saved, list) else []

    def _flush_channels(self):
        """Write the channel histories that changed, at most every HIST_FLUSH_MS."""
        if not self._dirty_channels:
            return
        now = self._now_ms()
        if self._last_hist_flush_ms and self._ms_since(self._last_hist_flush_ms) < HIST_FLUSH_MS:
            return
        self._last_hist_flush_ms = now
        pending = list(self._dirty_channels)
        self._dirty_channels.clear()
        for name in pending:
            if name in self._messages:
                self._store.save("ch-" + name, self._messages[name])

    @staticmethod
    def create_key():
        """A fresh 128-bit channel key as base64, for a new private channel."""
        try:
            import binascii
            import os
            return binascii.b2a_base64(os.urandom(16)).decode().strip()
        except Exception as e:
            print("MeshCore: key generation failed:", repr(e))
            return None

    def create_private_channel(self, name):
        """A private channel with a newly generated key: (ok, err). Share it with channel_uri()."""
        key = self.create_key()
        if not key:
            return (False, "could not generate a key")
        ok, err = self.add_channel(name, key)
        return (ok, err)

    def channel_uri(self, name):
        """meshcore://channel/add?... for a channel, to show as a QR. None for a Public channel."""
        ch = self.get_channel(name)
        if ch is None:
            return None
        return channel_share_uri(ch.name, ch.secret[:16])

    def _prepare_channel(self, name, psk_b64):
        """(channel, None) for what the two fields describe, or (None, reason)."""
        name = (name or "").strip()
        psk_b64 = (psk_b64 or "").strip()
        for field in (psk_b64, name):          # the link may be pasted in either field
            link_name, link_key, link_err = parse_channel_uri(field)
            if link_err:
                return (None, link_err)
            if link_name is not None:
                other = (name if field is psk_b64 else psk_b64).strip()
                # a label typed next to the link is kept; an empty field takes the link's name
                if not other:
                    name = link_name
                psk_b64 = link_key
                break
        if not name:
            return (None, "give the channel a name")
        if name.startswith("#"):
            psk_b64 = ""        # a '#' name is a public channel: the key follows from the name
        elif psk_b64:
            psk_b64, key_err = normalize_channel_key(psk_b64)
            if key_err:
                return (None, key_err)
        try:
            if psk_b64:
                # explicit shared key -> private channel
                return (Channel.from_psk_base64(name, psk_b64), None)
            # bare name -> public hashtag channel with a name-derived key, so it
            # interoperates with other nodes' "#<name>" channel (MeshCore convention)
            return (Channel.from_hashtag_name(name), None)
        except Exception as e:
            return (None, "invalid channel (%s)" % e)

    def can_add_channel(self, name, psk_b64=""):
        """(ok, err) for what add_channel() would do, without doing it: the form can ask
        before it closes, and keep what was typed when something is wrong."""
        ch, err = self._prepare_channel(name, psk_b64)
        if ch is None:
            return (False, err)
        if self.get_channel(ch.name) is not None:
            return (False, "you already have '%s'" % ch.name)
        return (True, None)

    def add_channel(self, name, psk_b64=""):
        """Add a channel. Returns (ok, err).

        What you get depends on what you type:
          a name only            -> a public #channel (its key follows from the name)
          a name + a key         -> a private channel. The key is base64 or 32 hex characters
          a meshcore://channel/add link, in either field -> the channel the link names
        """
        ch, err = self._prepare_channel(name, psk_b64)
        if ch is None:
            return (False, err)
        if self.get_channel(ch.name) is not None:
            return (False, "channel '%s' already exists" % ch.name)
        self._channels.append(ch)
        if ch.name not in self._messages:
            saved = self._store.load("ch-" + ch.name, [])
            self._messages[ch.name] = saved if isinstance(saved, list) else []
        self._save_channels()
        self._notify("channels", None)
        return (True, None)

    def remove_channel(self, name):
        if name == PUBLIC_CHANNEL.name:
            return False  # the default public channel is not removable
        if self.get_channel(name) is None:
            return False
        self._channels = [c for c in self._channels if c.name != name]
        self._messages.pop(name, None)
        self._unread.pop(name, None)
        self._dirty_channels.discard(name)
        self._store.remove("ch-" + name)
        self._save_channels()
        self._notify("channels", None)
        return True

    # --- lifecycle ---------------------------------------------------------- #
    def start(self):
        if self._running:
            print("MeshCoreManager: already running")
            return
        self._running = True
        self.ensure_identity()     # first start: mint a keypair + a name, off-thread
        if simulation_mode:
            self._ensure_worker()
            self._start_simulation()
            return
        self._ensure_worker()
        self._spawn_radio_init()

    def _spawn_radio_init(self):
        """Start a radio bring-up thread, but only ONE at a time -- double-tapping the service
        toggle / Restart radio must not stack two threads hitting the shared SX1262 concurrently."""
        if self._bringup_in_progress:
            # A restart for new settings (preset, power) must not be lost: the running
            # bring-up does one more round when it is done.
            self._bringup_again = True
            print("MeshCoreManager: radio bring-up already in progress, once more after it")
            return
        self._bringup_in_progress = True
        self._spawn(self._radio_init_thread, (), "radio init")

    def _spawn(self, fn, args=(), what="job"):
        """Run fn(*args) on a thread of its own. A thread stack comes from internal RAM, and
        with Bluetooth on (F-CP-1) there is none left for one: then the worker runs the job
        between its other work, and the caller sees no difference except the wait. Without
        a worker it runs right here. True when it got a thread."""
        try:
            import _thread
            try:
                from mpos import TaskManager
                _thread.stack_size(TaskManager.good_stack_size())
            except Exception:
                pass
            _thread.start_new_thread(fn, tuple(args))
            return True
        except Exception as e:
            print("MeshCore: no thread for %s (%r), the worker runs it" % (what, e))
        if self._worker_running:
            self._jobs.append((fn, tuple(args), what))
        else:
            fn(*args)
        return False

    def _run_job(self):
        fn, args, what = self._jobs.pop(0)
        try:
            fn(*args)
        except Exception as e:
            print("MeshCore: %s failed: %r" % (what, e))

    def _reset_lora_via_ch32(self):
        """Hardware-reset the SX1262 via the CH32 expander (config reg 0x16): hold LoRa in
        reset then release, keeping LCD/aux powered.  The driver's own reset() toggles a
        dummy GPIO, so this is the only way to get a guaranteed-clean radio.

        Two consecutive writes to this register is a pattern the CH32 mishandles, in two
        distinct ways (MicroPythonOS#224):

          * If an LVGL expander read (buttons/joystick, 20-60Hz) lands between the two
            writes, the second is silently dropped ~4% of the time -- leaving the radio
            stuck in reset.  Pausing LVGL's timer handler removes the interleaved read.
          * If the two writes land too close together in time, coprocessor firmware v2.0.1
            can crash outright: black screen, ENODEV on all further I2C, hard power-cycle
            to recover.  Fixed in coprocessor firmware v2.0.2; wide spacing mitigates it.

        So: pause the task handler, and space the writes generously.  Measured upstream at
        0/150 failed toggles with this shape versus 6/150 without.  Returns True when the
        release was verified by reading the config register back.

        The 200ms *before* the first write is not padding: disable() only stops the handler
        being scheduled again, it does not interrupt a run already in flight on the main
        thread (we are on the worker thread here), so the sleep is what lets an in-progress
        expander read finish before we start writing.  The cost is a ~600ms UI freeze per
        recovery, which is the right trade against a black screen.
        """
        # Post-MicroPythonOS#231 the framework owns this; inherit it rather than racing it.
        try:
            from mpos import LoRaManager
            fn = getattr(LoRaManager, "reset_chip", None)
            if fn is not None:
                return self._log_ch32_reset(bool(fn()), "LoRaManager.reset_chip")
        except Exception as e:
            print("MeshCoreManager: LoRaManager.reset_chip failed, falling back:", repr(e))

        task_handler = None
        try:
            import time
            import mpos
            exp = getattr(mpos, "io_expander", None)
            if exp is None:
                return False    # no expander (other board / simulation): nothing to reset
            # a caller that paused the display (_quiet_display) keeps it paused until it is done
            task_handler = None if self._display_paused else getattr(
                getattr(mpos, "ui", None), "task_handler", None)
            if task_handler is not None:
                task_handler.disable()
            time.sleep_ms(200)
            exp.config = 0x03   # LoRa held in reset, LCD on, aux on
            time.sleep_ms(200)
            exp.config = 0x13   # LoRa released, LCD on, aux on
            time.sleep_ms(200)
            # config reads back as (lora_reset, remap, reboot, lcd_reset, aux_power);
            # lora_reset high means the chip is out of reset, i.e. 0x13 landed.
            return self._log_ch32_reset(bool(exp.config[0]), "CH32 expander")
        except Exception as e:
            print("MeshCoreManager: CH32 LoRa reset error:", repr(e))
            return self._log_ch32_reset(False, "CH32 expander (threw)")
        finally:
            if task_handler is not None:
                try:
                    task_handler.enable()
                except Exception as e:
                    print("MeshCoreManager: task_handler.enable failed:", repr(e))

    def _log_ch32_reset(self, ok, via):
        """Count and log one CH32 reset; returns `ok` so callers can `return` this directly.

        Counting lives here, in the single place every reset path ends up, so a fallback
        after LoRaManager.reset_chip throws cannot double-count the same attempt.  The line
        carries a timestamp and the running counts because fri3d-meshcore#7 wants reset
        frequency compared across OS versions, and a serial capture is the only way to get
        that number off a badge."""
        self._ch32_reset_count += 1
        if not ok:
            self._ch32_reset_fail_count += 1
        print("MeshCoreManager: CH32 LoRa reset %s via %s (t=%d, resets=%d, failed=%d)"
              % ("ok" if ok else "NOT VERIFIED", via, self._now_ms(),
                 self._ch32_reset_count, self._ch32_reset_fail_count))
        return ok

    def _bring_up_radio(self):
        """Reset + configure the radio for continuous RX. Returns True on success."""
        import time
        from mpos import LoRaManager, DeviceInfo
        fri3d = DeviceInfo.hardware_id == "fri3d_2026"
        # Not ready until setBlockingCallback below succeeds. Assigning self._radio during
        # begin() is not enough: if begin() throws on a wedged radio, the chip never gets
        # setBlockingCallback and send() then fails with "'SX1262' has no attribute
        # 'blocking'". TX/RX guard on this flag so they never touch a half-configured radio.
        self._radio_ready = False
        state = None
        # Claim the shared SX1262 before touching it. On an OS that arbitrates the radio
        # (MicroPythonOS#229) this is what stops us and lora_chat from driving the same chip
        # at once; on 0.17.x nothing arbitrates and it always succeeds. Bail out *before*
        # the CH32 reset -- resetting a radio another app is mid-transaction on is exactly
        # the collision the lock exists to prevent.
        if not mcbadge_radio.lock_acquire("meshcore"):
            print("MeshCoreManager: LoRa held by %s, not starting radio"
                  % (mcbadge_radio.lock_holder(),))
            return False
        # One CH32 reset per bring-up, not one per attempt. Every reset is two consecutive
        # writes to the coprocessor's config register, which is the pattern that can crash
        # it (see _reset_lora_via_ch32) -- so a failed begin() gets a second begin(), not a
        # second reset. Only a bring-up that still fails after that resets again, and
        # _attempt_reinit's backoff keeps those far apart.
        paused = self._quiet_display()
        # One try for the whole bring-up: begin() throws on a wedged chip, and a pause left
        # on would switch off the refresh pause around every later radio transaction.
        try:
            self._reset_lora_via_ch32()
            for attempt in (1, 2):
                if fri3d:
                    self._rf_sw = Pin(46, Pin.OUT)
                    self._rf_sw.value(1); print("RF_SW set to HIGH")
                # adapt(): the board decides which driver class radioChip is; the upstream
                # driver uses configure()/low-level recv/send, translated in mcbadge_radio.
                # After the CH32 reset above, an upstream driver must re-apply its
                # construction-time setup (TCXO, RF switch, IRQ routing) before begin().
                self._radio = mcbadge_radio.adapt(LoRaManager.radioChip)
                reinit = getattr(self._radio, "reinit", None)
                if reinit is not None:
                    reinit()
                state = self._radio.begin(**self._radio_kwargs())
                print("MeshCoreManager: begin state=%s (attempt %d)" % (state, attempt))
                if state == 0:
                    break
                time.sleep_ms(200)  # bad begin -> settle and retry once
            # Configure RX regardless of the reported begin state (best effort).
            try:
                # Receive continuously with no user IRQ callback; the worker thread polls the
                # DIO1 pin and IRQ flags itself (_poll_radio_rx). A Python callback ran in the
                # main VM thread and was starved when another app held LVGL/LCD-DMA.
                self._radio.setBlockingCallback(False, None)
                if fri3d:
                    self._radio.setDio2AsRfSwitch(False)
                    self._rf_sw.value(1); print("RF_SW set to HIGH")
                self._radio_ready = True
                print("MeshCoreManager: passive receive started, worker-polled (begin state=%s)" % state)
                return True
            except Exception as e:
                print("MeshCoreManager: RX setup failed:", repr(e))
                return False
        finally:
            self._unquiet_display(paused)

    def _radio_init_thread(self):
        import time
        while True:
            self._bringup_again = False
            time.sleep(1)
            if not self._running:
                # stop() came during the wait: do not claim and arm a radio nobody wants
                self._bringup_in_progress = False
                return
            ok = False
            try:
                ok = self._bring_up_radio()
            except Exception as e:
                print("MeshCoreManager: radio init failed:", repr(e))
            if ok and not self._running:
                # stopped while the chip was being set up: stop() could not sleep it yet
                self._sleep_radio()
                ok = False
            if not ok:
                # Hand the claim back (another LoRa app may want the radio). The service stays
                # on: the watchdog tries again with its back-off, instead of the radio staying
                # off until someone turns the service off and on (the toggle still said on).
                self._radio_ready = False
                mcbadge_radio.lock_release("meshcore")
                print("MeshCoreManager: radio did not start; the watchdog will try again")
            if not (self._bringup_again and self._running):
                break
            print("MeshCoreManager: settings changed during the bring-up: once more")
        self._bringup_in_progress = False
        # warm per-contact shared secrets off the UI/RX path (avoids the first-DM freeze/stall)
        self._spawn_secret_precompute()

    def _sleep_radio(self):
        self._radio_ready = False
        try:
            self._radio_lock.acquire()
            try:
                self._radio.sleep(retainConfig=False)
            finally:
                self._radio_lock.release()
        except Exception as e:
            print("MeshCoreManager: radio sleep error:", repr(e))

    def restart(self):
        """Recover a wedged radio: stop, reset via CH32, and re-init (from the UI)."""
        print("MeshCoreManager: restart requested")
        self._running = False
        self._radio_ready = False    # block TX/RX until bring-up re-completes
        # An explicit "Restart radio" is the user telling us to try again now, so drop any
        # backoff the watchdog had built up rather than making them wait it out.
        self._reinit_backoff_ms = REINIT_BACKOFF_MS
        if simulation_mode:
            self._running = True
            return
        self._running = True
        self._ensure_worker()
        self._spawn_radio_init()

    def stop(self):
        if not self._running:
            return
        self._running = False
        self._radio_ready = False
        # Nothing that was waiting goes out later: a message queued now and sent an hour
        # later, when the service comes back on, is a surprise for both ends of it.
        del self._tx_queue[:]          # in place: the worker may be holding the same list
        # Messages still waiting for an ack or an echo are not retried later: show them failed
        # instead of "sending" forever.
        for rec in list(self._retries):
            try:
                self._give_up(rec)
            except Exception as e:
                print("MeshCoreManager: stop, give up:", repr(e))
        self._retries = []
        if not simulation_mode and self._radio is not None:
            # hold the radio lock so we never sleep the chip while the worker is mid-SPI
            self._radio_lock.acquire()
            try:
                self._radio.sleep(retainConfig=False)
            except Exception as e:
                print("MeshCoreManager: stop/sleep error:", repr(e))
            finally:
                self._radio_lock.release()
            # Hand the chip back to the framework only after our own worker has let go of
            # it: this is the cross-app claim from _bring_up_radio, not the intra-app
            # _radio_lock above, and releasing it early would let another app start driving
            # the radio while we were still sleeping it.
            mcbadge_radio.lock_release("meshcore")
        self._flush_dirty_history()   # persist any coalesced DM history before going idle
        self._flush_channels()
        print("MeshCoreManager: stopped")

    # --- per-contact shared-secret precompute (keep ECDH off UI/RX threads) - #
    def _spawn_secret_precompute(self):
        """Warm each contact's X25519 shared secret on a background thread so the ~0.6s ECDH
        never runs on the UI thread (send_dm) or the RX worker (decode). MicroPython round-robins
        threads, so this doesn't block RX polling. Only one such thread runs at a time."""
        if simulation_mode or self._secrets_thread_running or not self.has_identity():
            return
        if not any(c.get("secret") is None for c in self._contacts.values()):
            return
        self._secrets_thread_running = True
        self._spawn(self._secret_precompute_thread, (), "secret precompute")

    def _secret_precompute_thread(self):
        try:
            for contact in list(self._contacts.values()):
                if not self._running:
                    break   # service turned off -> stop precomputing
                if contact.get("secret") is None:
                    self._node_secret(contact)   # computes + caches on the contact dict
        except Exception as e:
            print("MeshCoreManager: secret precompute error:", repr(e))
        finally:
            self._secrets_thread_running = False

    # --- receive path ------------------------------------------------------- #
    def _poll_radio_rx(self):
        """Poll for a received packet from the WORKER thread and enqueue it.

        RX is serviced here rather than from a DIO1 pin interrupt: the soft IRQ ran via
        micropython.schedule in the main VM thread and was starved whenever another app
        held the CPU (its LVGL loop / LCD DMA on the shared SPI bus 2), so backgrounded RX
        dropped most packets. The dedicated worker thread runs regardless of which app is
        foreground. DIO1 is mapped to RX_DONE only, so a cheap GPIO read gates the (SPI)
        status read. The lock serialises this against TX (both do SPI on bus 2).

        Returns True if a packet was received and queued.
        """
        if not self._radio_ready or self._radio is None:
            return False
        try:
            if not self._radio.irq.value():   # DIO1 low -> nothing pending (no SPI needed)
                return False
        except Exception:
            pass  # pin read unavailable -> fall through to the SPI status check
        rc = mcbadge_radio.consts(self._radio)
        got = False
        paused = self._quiet_display()
        self._radio_lock.acquire()
        try:
            events = self._radio.getIrqStatus()
            if events & rc.RX_DONE:
                rssi = self._radio.getRSSI()
                snr = self._radio.getSNR()
                msg, err = self._radio.recv()   # re-arms RX + clears IRQ (via _readData)
                if err == 0 and msg and len(msg) > 0:
                    self._rx_queue.append((bytes(msg), rssi, snr))
                    self._last_rx_ms = self._now_ms()
                    got = True
                else:
                    print("MeshCoreManager: recv err=%s"
                          % mcbadge_radio.status_name(self._radio, err))
            else:
                # DIO1 high but no RX_DONE (unexpected): clear and re-arm so we don't spin.
                self._radio.clearIrqStatus()
                self._radio.startReceive()
        except Exception as e:
            # recv may have thrown before re-arming -> force RX back on so we don't stall.
            print("MeshCoreManager: rx poll exception:", repr(e))
            try:
                self._radio.startReceive()
            except Exception as e2:
                print("MeshCoreManager: re-arm failed:", repr(e2))
        finally:
            self._radio_lock.release()
            self._unquiet_display(paused)
        return got

    def _rx_pending(self):
        """True if a packet is waiting in the radio (DIO1 high) -- don't TX over it."""
        if simulation_mode or self._radio is None:
            return False
        try:
            return bool(self._radio.irq.value())
        except Exception:
            return False

    def _enqueue_tx(self, raw, scope=None):
        """Queue an outgoing packet; the worker transmits it in the next RX gap. All TX flows
        through here so the worker thread is the SOLE owner of the radio (no cross-thread SPI).

        It goes out a quarter to half a second from now (TX_DELAY_MIN_MS..TX_DELAY_MAX_MS), not
        at once: the node it answers is still coming back from its own transmit."""
        span = TX_DELAY_MAX_MS - TX_DELAY_MIN_MS
        delay = TX_DELAY_MIN_MS + (self._rand_byte() * span) // 255
        raw = mcbadge_scope.scope_raw(bytes(raw), self._scope_key(scope))
        self._tx_queue.append((raw, self._now_ms() + delay))

    # Phone-app settings the badge keeps and reports back but does not act on (tuning,
    # telemetry modes, multi-acks, the auto-add type filter): the app's settings screens
    # then work, and say what was set. Kept in the prefs key "phone_opts".
    def phone_opt(self, key, default=0):
        try:
            return int((self._prefs().get_dict("phone_opts", {}) or {}).get(key, default))
        except Exception:
            return default

    def set_phone_opts(self, **values):
        try:
            with _PrefsEdit() as (p, ed):
                opts = dict(p.get_dict("phone_opts", {}) or {})
                for k, v in values.items():
                    opts[k] = int(v) & 0xFFFFFFFF
                ed.put_dict("phone_opts", opts)
            return True
        except Exception as e:
            print("MeshCore: phone settings not saved:", repr(e))
            return False

    def set_phone_scope(self, key):
        """The phone app's flood scope while it is connected (CMD_SET_FLOOD_SCOPE_KEY): a
        16-byte transport key, "-" for unscoped, or None for the badge's own settings. As in
        the firmware it wins over every other scope; it ends when the phone disconnects."""
        self._phone_scope = key

    def advert_path(self, prefix):
        """(time, raw path length, path) of the last advert heard from the node whose public
        key starts with `prefix` (bytes), or None."""
        h = bytes(prefix).hex()
        for pub, node in self._nodes.items():
            if pub.startswith(h) and node.get("adv_path"):
                return node["adv_path"]
        return None

    def _scope_key(self, scope=None):
        """The transport key to send a flood with, or None (unscoped). scope: a channel's own
        scope (see channel_scope), "-" for none, or None/"" for the flood_scope setting.
        Cached per name: the key is a SHA-256."""
        phone = getattr(self, "_phone_scope", None)
        if phone is not None:
            return None if phone == "-" else phone
        if scope == "-":
            return None
        name = scope or self.get_setting("flood_scope") or ""
        cache = getattr(self, "_scope_cache", None)
        if not isinstance(cache, dict):
            cache = self._scope_cache = {}
        if name not in cache:
            try:
                cache[name] = mcbadge_scope.region_key(name)
            except ValueError:
                cache[name] = None
        return cache[name]

    def channel_scope(self, name):
        """A channel's own flood scope (F-CH-7): "" = the general setting, "-" = unscoped,
        else a region name."""
        return self.get_channel_opt(name, "scope", "") or ""

    def set_channel_scope(self, name, value):
        """Returns (ok, err)."""
        value = (value or "").strip()
        if value != "-":
            try:
                value = mcbadge_scope.clean_region(value)
            except ValueError as e:
                return (False, str(e))
        self.set_channel_opt(name, "scope", value)
        return (True, None)

    def _quiet_display(self):
        """Stop screen refreshes from starting (see DISPLAY_SETTLE_MS). Returns True when the
        caller has to end that with _unquiet_display(). Calls may nest: only the outermost one
        counts."""
        if self._display_paused:
            return False
        th = None
        try:
            import mpos
            import time
            th = getattr(getattr(mpos, "ui", None), "task_handler", None)
            if th is None:
                return False
            th.disable()
            self._display_paused = True
            time.sleep_ms(DISPLAY_SETTLE_MS)   # let a refresh that was already queued finish
            return True
        except Exception as e:
            print("MeshCoreManager: could not pause the display:", repr(e))
            self._display_paused = False
            if th is not None:
                try:
                    th.enable()
                except Exception:
                    pass
            return False

    def _unquiet_display(self, paused):
        if not paused:
            return
        self._display_paused = False
        try:
            import mpos
            th = getattr(getattr(mpos, "ui", None), "task_handler", None)
            if th is not None:
                th.enable()
        except Exception as e:
            print("MeshCoreManager: could not resume the display:", repr(e))

    def _check_rf_switch(self):
        """The antenna switch (GPIO 46) must sit on the receive path except during a transmit,
        which happens in this same thread. Once after a boot the radio reported 'listening' and
        heard nothing at all until it was brought up again, so keep an eye on the pin."""
        if self._rf_sw is None:
            return
        try:
            if not self._rf_sw.value():
                self._rf_sw.value(1)
                self._rf_switch_fixes += 1
                print("MeshCoreManager: antenna switch was off the receive path; put back")
        except Exception as e:
            print("MeshCoreManager: RF switch check error:", repr(e))

    def _rx_watchdog(self):
        """Periodically (~2s) make sure the radio is still in continuous RX, and recover it
        if not.

        In continuous mode the SX1262 shouldn't leave RX on its own, but a TX that overran or
        an SPI glitch on the LCD-shared bus can drop it to STANDBY (DIO1 never rises -> silently
        deaf) or wedge it entirely (GetStatus returns 0x00 = unresponsive on SPI). A standby
        gets a light re-arm; a hard wedge (0x00) or a persistent problem gets a full re-init."""
        if simulation_mode or not self._running:
            return               # stopped: no re-init that would claim the radio again
        self._check_rf_switch()
        import time
        now = time.ticks_ms()
        if self._radio is None:
            # The bring-up never ran. Seen at every boot so far: "could not start radio init:
            # can't create thread" (the OS starts several services at once, and thread stacks are not all
            # there yet). Nothing retried it, so the radio stayed off until a restart by hand.
            # Do the bring-up from here instead, rate limited like any other re-init.
            if not self._bringup_in_progress:
                self._attempt_reinit(now)
            return
        if time.ticks_diff(now, self._last_rx_check_ms) < 2000:
            return
        self._last_rx_check_ms = now
        # Bring-up never completed / a previous re-init failed -> recovery is the only option,
        # unless a bring-up is running right now. Resetting and reconfiguring the chip from two
        # threads at once is how every start (later than 5s after boot, when the rate limiter
        # no longer holds) ended in a double CH32 reset.
        if not self._radio_ready:
            if self._bringup_in_progress:
                return
            self._attempt_reinit(now)
            return
        reinit = False
        if not self._radio_lock.acquire(0):
            return  # bus busy (mid RX/TX) -> check again next tick
        try:
            paused = self._quiet_display()
            st = self._radio.getStatus()
            if st == 0x00:
                # The chip did not answer. That is not always a wedged radio: the SX1262 shares
                # its SPI bus with the LCD, and a read during the LCD's traffic returns zeros.
                # Measured on badges: no silence ever cleared by itself, not in 180 ms and not in
                # 1.5 s (0 glitches out of every silence seen). So ask for half a second only: a
                # longer wait just keeps the radio deaf longer before the reset that is needed.
                for _ in range(5):
                    time.sleep_ms(100)
                    st = self._radio.getStatus()
                    if st != 0x00:
                        break
                if st != 0x00:
                    self._spi_glitches += 1
                    print("MeshCoreManager: SPI silent, then 0x%02x again (no reset needed)" % st)
                else:
                    # Which state was the chip left in? The coprocessor's config register holds
                    # the LoRa reset line (first field) next to the LCD's; noting it with every
                    # wedge tells whether something else pulled that line.
                    try:
                        import mpos
                        exp = getattr(mpos, "io_expander", None)
                        if exp is not None:
                            print("MeshCoreManager: chip silent; coprocessor config %s"
                                  % (exp.config,))
                    except Exception:
                        pass
            self._last_status_byte = st          # stash for the UI diagnostics (no SPI there)
            # chip mode = status bits [6:4]; 0x50 = RX (healthy).
            if (st & 0x70) == 0x50:
                # In receive, but is it still able to hear? Seen on a badge: status RX for 21
                # minutes, not one packet, with the chip's RX timeout flag (0x0200) left set.
                # DIO1 only carries RX_DONE, so the poller never looked, and nothing ever
                # cleared the flag or started receiving again. A restart cleared it.
                try:
                    irq = self._radio.getIrqStatus()
                except Exception:
                    irq = 0
                if irq & 0x0200:
                    self._rx_timeouts += 1
                    print("MeshCoreManager: RX timeout flag was left set; listening again")
                    self._radio.clearIrqStatus()
                    self._radio.startReceive()
                if self._rx_bad:
                    print("MeshCoreManager: RX recovered")
                self._rx_bad = 0
                self._reinit_backoff_ms = REINIT_BACKOFF_MS   # healthy again -> forget the backoff
            else:
                self._rx_bad += 1
                if self._rx_bad == 1:   # log the transition once, not every 2s
                    print("MeshCoreManager: RX watchdog -- not in RX (status 0x%02x)" % st)
                # 0x00 = chip not answering SPI (hard wedge): a startReceive can't fix it.
                if st == 0x00 or self._rx_bad >= 3:
                    reinit = True
                else:
                    self._radio.clearIrqStatus()
                    self._radio.startReceive()
        except Exception as e:
            print("MeshCoreManager: RX watchdog error:", repr(e))
            reinit = True
        finally:
            self._radio_lock.release()
            self._unquiet_display(paused)
        if reinit:
            self._attempt_reinit(now)

    def _attempt_reinit(self, now):
        """Recover a wedged radio via a full re-init (CH32 reset + begin + setBlockingCallback).

        Rate-limited so a radio that's momentarily un-recoverable (e.g. the LCD is mid
        app-switch and hammering the shared SPI bus) doesn't thrash the CH32/SPI or flood the
        serial -- but it keeps retrying, so it self-heals as soon as the bus goes quiet.

        The delay doubles on each consecutive failure (5s -> 60s cap) and resets as soon as
        the watchdog sees RX again.  A flat 5s meant a radio that could not be recovered at
        all -- a dead module, or a coprocessor already wedged -- kept writing the CH32 config
        register every 5s forever, which is exactly the traffic that firmware v2.0.1 crashes
        on.  Backing off turns an unrecoverable radio into a quiet one instead of a badge
        that black-screens itself."""
        import time
        if self._bringup_in_progress or not self._running:
            return      # another thread is mid bring-up, or the service was stopped
        # (None = no re-init yet, or "hurry": 0 was a real tick value, and between days 6.2
        # and 12.4 of uptime ticks_diff(now, 0) is negative, which blocked every re-init)
        if (self._last_reinit_ms is not None
                and time.ticks_diff(now, self._last_reinit_ms) < self._reinit_backoff_ms):
            return
        self._last_reinit_ms = now
        self._rx_bad = 0
        self._reinit_count += 1
        print("MeshCoreManager: radio re-init (recovering wedged radio, backoff=%dms)"
              % self._reinit_backoff_ms)
        self._bringup_in_progress = True   # keeps restart()/the watchdog out while we reset
        try:
            self._bring_up_radio()   # sets _radio_ready True on success
        except Exception as e:
            print("MeshCoreManager: re-init failed:", repr(e))
        finally:
            self._bringup_in_progress = False
        # Grow unconditionally. _bring_up_radio reports success as soon as setBlockingCallback
        # returns -- deliberately, since it configures RX best-effort even on a bad begin() --
        # so its return value does not mean the radio is actually hearing anything. Only the
        # watchdog seeing chip mode RX proves that, and that is where the backoff is cleared.
        self._reinit_backoff_ms = min(self._reinit_backoff_ms * 2, REINIT_BACKOFF_MAX_MS)

    def _ensure_worker(self):
        if self._worker_running:
            return
        self._worker_running = True
        try:
            import _thread
            try:
                from mpos import TaskManager
                _thread.stack_size(TaskManager.good_stack_size())
            except Exception:
                pass  # stack sizing is device-only; fine to skip off-badge
            _thread.start_new_thread(self._process_loop, ())
        except Exception as e:
            self._worker_running = False
            print("MeshCoreManager: could not start worker:", repr(e))

    def _process_loop(self):
        import time
        # Nothing may end this thread by surprise: _worker_running stays True while it runs,
        # and start() only makes a new worker when it is False.
        try:
            while self._running:
                try:
                    # 1) Service the radio first (fast: DIO1 gate + recv into the queue).
                    did_rx = False
                    if not simulation_mode:
                        try:
                            did_rx = self._poll_radio_rx()
                        except Exception as e:
                            print("MeshCoreManager: rx poll error:", repr(e))
                    # 2) Process at most one queued packet (AES decode / UI notify -- CPU work that
                    #    must NOT sit between recv and the next poll for long).
                    did_proc = False
                    if self._rx_queue:
                        try:
                            raw, rssi, snr = self._rx_queue.pop(0)
                            self._ingest(raw, rssi=rssi, snr=snr)
                            did_proc = True
                        except Exception as e:
                            print("MeshCoreManager: process exception:", repr(e))
                    # 3) Transmit one queued outgoing packet -- but only in a gap: not right after an
                    #    RX and only when no packet is mid-reception (DIO1 low). The worker is the SOLE
                    #    owner of the radio, so all TX happens here (never from a UI thread).
                    did_tx = False
                    if (self._tx_queue and (simulation_mode or self._radio_ready)
                            and not did_rx and not self._rx_pending()):
                        raw, due = self._tx_queue[0]
                        if simulation_mode or self._ms_since(due) >= 0:
                            self._tx_silent = False
                            try:
                                self._transmit(raw)
                            except Exception as e:
                                print("MeshCoreManager: tx drain error:", repr(e))
                            q = self._tx_queue           # stop() may have emptied it meanwhile
                            if q and q[0][0] is raw:
                                if self._tx_silent and self._tx_holds < TX_SILENT_HOLDS:
                                    # The chip did not answer: the packet stays first in line and
                                    # waits a second, so the watchdog gets to reset the chip first.
                                    self._tx_holds += 1
                                    q[0] = (raw, self._now_ms() + 1000)
                                else:
                                    if self._tx_silent:
                                        print("MeshCoreManager: chip still silent, packet dropped")
                                    self._tx_holds = 0
                                    q.pop(0)
                            did_tx = True
                    # 4) The RX watchdog, every iteration (it limits itself to once per 2 s). It used
                    # to run only when there was nothing to do, so a queue that kept the loop busy kept
                    # a wedged radio wedged.
                    self._rx_watchdog()
                    # 5) The phone app link: commands in, answers and pushes out. Then one job that
                    #    found no thread of its own (_spawn).
                    did_app = self._companion_tick()
                    if self._jobs:
                        self._run_job()
                        did_app = True
                    # 6) Idle: retries, flushing the histories, adverts, retention.
                    if not did_rx and not did_proc and not did_tx and not did_app:
                        if self._auto_replies:
                            try:
                                self._auto_reply_tick()
                            except Exception as e:
                                print("MeshCoreManager: auto reply error:", repr(e))
                        if self._retries:
                            try:
                                self._retry_tick()
                            except Exception as e:
                                print("MeshCoreManager: retry error:", repr(e))
                        if self._dirty_history:
                            self._flush_dirty_history()
                        self._flush_channels()
                        self._flush_server_names()
                        self._maybe_auto_advert()
                        self._maybe_apply_retention()
                        self._maybe_wifi_catchup()
                        time.sleep(0.02)   # portable (MicroPython + CPython)
                    else:
                        time.sleep_ms(2)   # never spin: the badge has other threads to run
                except Exception as e:
                    print("MeshCoreManager: worker error:", repr(e))
                    time.sleep_ms(100)
        finally:
            try:
                self._stop_companion()
            except Exception as e:
                print("MeshCoreManager: phone link stop:", repr(e))
            self._worker_running = False
            try:
                self._flush_dirty_history()   # persist anything pending as the worker exits
                self._flush_channels()
                self._flush_server_names(force=True)
            except Exception as e:
                print("MeshCoreManager: final flush:", repr(e))
            if self._running:
                # start() came while this worker was on its way out and saw it still running:
                # it made no new one, so this one hands over.
                self._ensure_worker()

    # --- the MeshCore phone app over Bluetooth (F-CP-1) ---------------------- #
    def companion_pin(self):
        """The 6-digit PIN the phone pairs with, made on first use."""
        pin = self.get_setting("companion_pin")
        if not pin or pin < 100000:
            pin = getattr(self, "_pin_made", None)
            if pin is None:
                import os
                pin = 100000 + int.from_bytes(os.urandom(4), "big") % 900000
                self._pin_made = pin       # the same PIN this boot, also when it cannot be saved
            self._settings.set("companion_pin", pin)
        return pin

    def companion_status(self):
        """For the settings screen: {"on", "running", "connected", "paired", "app", "pin",
        "name", "failed"}."""
        st = {"on": bool(self.get_setting("companion")), "running": self._ble is not None,
              "connected": False, "paired": False, "app": "", "pin": self.companion_pin(),
              "name": self._companion_name(), "failed": self._ble_failed,
              "low_memory": self._ble_low_memory, "wifi_wait": self._wifi_wait,
              "wifi_held": self._wifi_held}
        if self._ble is not None:
            try:
                st.update(self._ble.status())
            except Exception:
                pass
        return st

    @staticmethod
    def internal_free():
        """Free internal RAM in bytes (all regions outside the PSRAM), or None off-badge."""
        try:
            import esp32
            return sum(x[1] for x in esp32.idf_heap_info(esp32.HEAP_DATA) if x[0] < 1000000)
        except Exception:
            return None

    def _companion_name(self):
        return "MeshCore-" + self.nickname()

    def _companion_tick(self):
        """On the worker thread: start or stop the Bluetooth link as the setting says, and
        move its frames. True when it did something."""
        want = bool(self.get_setting("companion")) and not simulation_mode
        if not want:
            self._ble_failed = False
            if self._ble is not None:
                self._stop_companion()
            return False
        if self._ble is None:
            if self._ble_failed:
                return False
            # Bluetooth takes nearly all internal RAM, where thread stacks come from: start it
            # once the radio is up and the OS has finished booting (its own threads).
            if (not self._radio_ready or self._bringup_in_progress or not self.has_identity()
                    or self._uptime_s() < BLE_START_AFTER_S):
                return False
            free = self.internal_free()
            self._ble_low_memory = free is not None and free < BLE_MIN_INTERNAL_FREE
            if self._ble_low_memory:
                if self._ble_mem_note_ms is None or self._ms_since(self._ble_mem_note_ms) > 60000:
                    self._ble_mem_note_ms = self._now_ms()
                    print("MeshCore: phone app link waits for internal RAM (%d bytes free)" % free)
                return False
            # Measured 2026-12-08: Bluetooth takes 60.5 KB of internal RAM and a pairing about
            # 3.7 KB more, and a badge that used WiFi since boot keeps only ~66 KB (the WiFi
            # driver never gives its memory back). Starting WiFi while Bluetooth is on would
            # run the internal RAM out: hold the OS's WiFi busy flag for as long as the link is
            # on, so neither its auto-connect nor the WiFi settings can start it.
            self._wifi_wait = not self._hold_wifi(True)
            if self._wifi_wait:
                return False
            try:
                if self._companion is None:
                    self._companion = mcbadge_companion.Companion(self, self.companion_pin())
                self._ble = mcbadge_ble.BleTransport(self._companion, self._companion_name(),
                                                     self.companion_pin(), self._store)
                print("MeshCore: phone app link on, as %s" % self._companion_name())
            except Exception as e:
                self._ble_failed = True
                self._ble = None
                self._hold_wifi(False)
                print("MeshCore: phone app link failed to start:", repr(e))
                return False
        try:
            return self._ble.pump()
        except Exception as e:
            print("MeshCore: phone app link error:", repr(e))
            return False

    def _stop_companion(self):
        if self._ble is not None:
            try:
                self._ble.stop()
            except Exception as e:
                print("MeshCore: phone app link stop:", repr(e))
            self._ble = None
            print("MeshCore: phone app link off")
        self._hold_wifi(False)
        if self._companion is not None:
            self._companion.close()
            self._companion = None

    def _maybe_wifi_catchup(self):
        """Do the OS's WiFi auto-connect when its boot service could not (MicroPythonOS 0.23.1
        fails to start WifiBootService with "can't create thread" on some boots): no WiFi, so no
        NTP and the clock stays in 2000. From the worker's idle time, WIFI_CATCHUP_AFTER_S after
        the start, then once a minute, at most WIFI_CATCHUP_TRIES times; only with saved networks,
        the phone link off (it needs the RAM WiFi takes) and WiFi not busy. On its own thread:
        a connect blocks for up to 13 s, which the radio worker cannot spare. A successful connect
        syncs the time (WifiService.connect)."""
        state = self._wifi_catchup
        if state is None or simulation_mode:
            return
        up = self._uptime_s()
        if up < state[0]:
            return
        state[0] = up + 60
        try:
            from mpos.net.wifi_service import WifiService
            if (self.get_setting("companion") or self._wifi_held or state[1] >= WIFI_CATCHUP_TRIES
                    or not WifiService.get_saved_networks()):
                self._wifi_catchup = None
                return
            if WifiService.wifi_busy:
                return                           # the OS is connecting (or scanning) right now
            import network
            if network.WLAN(network.STA_IF).isconnected():
                self._wifi_catchup = None
                return
            state[1] += 1
            import _thread
            try:
                from mpos import TaskManager
                _thread.stack_size(TaskManager.good_stack_size())
            except Exception:
                pass
            _thread.start_new_thread(WifiService.auto_connect, ())
            print("MeshCore: WiFi was not connected at boot, auto-connect started (try %d)" % state[1])
        except Exception as e:
            print("MeshCore: WiFi catch-up:", repr(e))

    def _hold_wifi(self, on):
        """Claim (on) or release MicroPythonOS's WiFi busy flag. Claiming touches no hardware:
        its auto-connect, reconnect, scan, connect and hotspot all check the flag first.
        Returns False when WiFi is busy with something else right now (try again later)."""
        try:
            from mpos.net.wifi_service import WifiService
        except ImportError:
            return True                          # the desktop: no OS WiFi
        if on:
            if self._wifi_held:
                return True
            try:
                if not WifiService._acquire_busy():
                    return False
            except Exception as e:
                print("MeshCore: WiFi busy flag not claimed:", repr(e))
                return True
            self._wifi_held = True
            return True
        if self._wifi_held:
            WifiService.wifi_busy = False
            self._wifi_held = False
        return True
    def companion_forget_phones(self):
        """Forget every paired phone (they pair again with the PIN)."""
        if self._ble is not None:
            self._ble.forget_bonds()
        else:
            try:
                self._store.remove(mcbadge_ble.BOND_STORE)
            except Exception:
                pass

    @staticmethod
    def _meta(rssi, snr):
        parts = []
        if rssi is not None:
            parts.append("RSSI=%s" % rssi)
        if snr is not None:
            parts.append("SNR=%s" % snr)
        return " ".join(parts)

    def _ingest(self, msg, rssi=None, snr=None):
        self._count += 1
        try:
            pkt = MeshCorePacket.parse(msg)
        except ValueError as e:
            print("MeshCore unparseable #%d: %s  hex=%s" % (self._count, e, msg.hex()))
            self._log("#%d UNPARSEABLE (%s) %dB %s" % (self._count, e, len(msg), msg.hex()))
            return

        pkt.rssi = rssi
        pkt.snr = snr
        meta = self._meta(rssi, snr)

        # De-duplicate flooded copies (direct + via repeater carry the same payload).
        try:
            h = pkt.packet_hash()
        except Exception:
            h = None
        if h is not None and not self._remember(h):
            self._note_echo(h, pkt)   # one of OUR packets, re-flooded by a repeater
            return
        hops = pkt.path_hash_count()
        if hops:   # this copy travelled through at least one repeater
            self._repeater_heard = True

        if pkt.payload_type == PAYLOAD_TYPE_ADVERT:
            self._handle_advert(pkt, rssi, snr, meta)
        elif pkt.payload_type == PAYLOAD_TYPE_GRP_TXT and self._handle_group_text(pkt, rssi, meta):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_TXT_MSG and (self._handle_server_text(pkt)
                                                           or self._handle_dm(pkt, rssi, meta)):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_PATH and self._handle_path(pkt):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_ACK and self._handle_ack(pkt):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_RESPONSE and self._handle_response(pkt):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_TRACE and self._handle_trace(pkt):
            pass
        elif pkt.payload_type == PAYLOAD_TYPE_CONTROL and self._handle_control(pkt):
            pass
        else:
            summary = pkt.summary()
            print("MeshCore packet #%d: %s  hex=%s" % (self._count, summary, msg.hex()))
            # always keep a raw log line (the Packet log screen shows them, F-RD-5)
            self._log("#%d %s" % (self._count, summary))
            return
        self._log("#%d %s  decoded" % (self._count, pkt.summary()))

    def _dup_message(self, key, ts, window=0):
        """True if this message was already shown -- i.e. it is a RESEND of one.

        The packet-hash de-dup above cannot catch a resend: a resend is deliberately a
        different packet (that is the only way the mesh will re-flood it), so without this
        the same message would appear twice in the chat. A DM's attempts carry the same
        timestamp, its second round one second more (window=1). A channel's attempts step it by one (ts, ts+1, ts+2), so a
        small window catches those while still letting someone genuinely repeat themselves
        a few seconds later."""
        prev = self._recent.get(key)
        if prev is not None:
            if abs(ts - prev) <= window:
                return True
            self._recent[key] = ts       # same text, but a new message
            return False
        self._recent[key] = ts
        self._recent_order.append(key)
        while len(self._recent_order) > SEEN_MAX:
            self._recent.pop(self._recent_order.pop(0), None)
        return False

    def _remember(self, h):
        """Record a packet hash; returns False if it was already seen."""
        if h in self._seen_set:
            return False
        self._seen.append(h)
        self._seen_set.add(h)
        if len(self._seen) > SEEN_MAX:
            self._seen_set.discard(self._seen.pop(0))
        return True

    def _handle_advert(self, pkt, rssi, snr, meta):
        try:
            adv = parse_advert(pkt.payload)
        except ValueError as e:
            print("MeshCore: advert parse error:", e)
            return
        hops = pkt.path_hash_count()
        # ignore our own advert (echoed back by a repeater)
        pub, _ = self.get_identity()
        if pub is not None and adv["pubkey"] == pub.hex():
            return
        if not ADV_TYPE_CHAT <= adv.get("type", 0) <= ADV_TYPE_SENSOR:
            return       # not one of the four node types: a packet that arrived damaged
        # An advert that is not newer than the last one of this node is an old one played back
        # (or a node whose clock went back): it still counts as "heard", but its name,
        # position and time change nothing. The firmware drops such adverts the same way.
        last = (self._nodes.get(adv["pubkey"]) or {}).get("timestamp")
        c_last = (self._contacts.get(adv["pubkey"]) or {}).get("advert_ts")
        if c_last is not None and (last is None or c_last > last):
            last = c_last
        now = self.now_s()
        future = now is not None and adv["timestamp"] > now + 3600
        if future or (last is not None and adv["timestamp"] <= last):
            # (A time far ahead would make every later genuine advert look old: refused too.)
            self._heard_again(adv["pubkey"], rssi, snr, hops)
            print("MeshCore: advert of %s %s: only marked heard" % (
                adv["id"], "from the future" if future else "not newer than the last one"))
            return
        name = adv.get("name") or ""
        if "\\x" in name or any(ord(c) < 32 for c in name):
            name = ""   # undecodable bytes are not a name
        if name and adv["type"] in (ADV_TYPE_REPEATER, ADV_TYPE_ROOM):
            self._keep_server_name(adv["pubkey"], name)
        if not name:
            # an advert without a name is still a node: label it with what it is
            name = "%s %s" % (ADV_TYPE_NAMES[adv["type"]], adv["id"])
        adv["name"] = name
        # Repeaters, room servers and sensors are kept too: the Discovered list shows the
        # whole network around the badge. Only chat nodes can be chatted with (add_contact).
        self._seq += 1
        node = self._nodes.get(adv["pubkey"], {})
        new_node = not node
        node.update(adv)
        node["rssi"] = rssi
        node["snr"] = snr
        node["hops"] = hops
        node["seq"] = self._seq
        node["heard_ms"] = self._now_ms()
        # the route the advert came along, for the phone app (CMD_GET_ADVERT_PATH)
        node["adv_path"] = (self.now_s() or 0, pkt.path_len_raw, bytes(pkt.path))
        self._nodes[adv["pubkey"]] = node
        if new_node and adv["type"] == ADV_TYPE_CHAT and adv["pubkey"] not in self._contacts:
            self._post_new_node_notification(name, hops)
        # cap learned companions (RAM): evict the least-recently-heard non-contact
        if new_node and len(self._nodes) > MAX_NODES:
            self._evict_oldest_node()
        # if this companion is already a contact, refresh its live signal / last-heard
        # (contact *details* are persisted separately; live radio info stays in RAM).
        limit = self.get_setting("auto_add_hops")
        if (limit and adv["type"] == ADV_TYPE_CHAT and hops <= limit
                and adv["pubkey"] not in self._contacts):
            ok, err = self.add_contact(adv["pubkey"], adv.get("name"))
            print("MeshCore: %s is added as a contact automatically (%d hops): %s"
                  % (adv.get("name") or adv["id"], hops, "ok" if ok else err))
        self._learn_clock(adv.get("timestamp"), adv["pubkey"])
        c = self._contacts.get(adv["pubkey"])
        if c is not None:
            c["rssi"] = rssi
            c["snr"] = snr
            c["seq"] = self._seq
            c["hops"] = hops
            c["heard_ms"] = self._now_ms()
            c["lat"] = adv.get("lat")
            c["lon"] = adv.get("lon")
            c["advert_ts"] = adv.get("timestamp")
            # A contact's name follows its advertised name, but only once the advert's
            # signature checks out: anyone can send an advert with a contact's public key.
            # Checking takes seconds, so it runs as a job; renames are rare.
            new_name = adv.get("name")
            if new_name and new_name != c.get("name"):
                self._spawn(self._verified_rename, (adv["pubkey"], new_name, bytes(pkt.payload)),
                            "advert check")
        print("MeshCore node: %s (%s) id=%s hops=%s %s [UNVERIFIED]" % (
            node.get("name") or "?", adv.get("type_name"), node.get("id"), hops, meta))
        self._notify("node", node)

    def _heard_again(self, pubkey_hex, rssi, snr, hops):
        """A node was heard: signal and last-heard, nothing else."""
        self._seq += 1
        for table in (self._nodes, self._contacts):
            n = table.get(pubkey_hex)
            if n is not None:
                n["rssi"], n["snr"], n["hops"] = rssi, snr, hops
                n["seq"], n["heard_ms"] = self._seq, self._now_ms()

    def _verified_rename(self, pubkey_hex, new_name, payload):
        """Rename a contact to the name in its advert, if the advert's signature is valid."""
        try:
            pub = bytes(payload[0:32])
            ts = int.from_bytes(payload[32:36], "little")
            msg = advert_signed_message(pub, ts, payload[100:])
            if not mcbadge_crypto.verify(pub, bytes(payload[36:100]), msg):
                print("MeshCore: advert renaming %s to '%s' has a bad signature: ignored"
                      % (pubkey_hex[:8], new_name))
                return
        except Exception as e:
            print("MeshCore: advert check error:", repr(e))
            return
        c = self._contacts.get(pubkey_hex)
        if c is None or c.get("name") == new_name:
            return
        print("MeshCore: contact %s renamed '%s' -> '%s'" % (pubkey_hex[:8], c.get("name"), new_name))
        c["name"] = new_name
        self._save_contacts()
        self._notify("contacts", pubkey_hex)

    def _evict_oldest_node(self):
        """Drop the least-recently-heard learned companion to bound RAM. Contacts keep their
        own persisted record in self._contacts, so evicting them from the learned list is safe."""
        try:
            oldest = min(self._nodes, key=lambda k: self._nodes[k].get("seq", 0))
            del self._nodes[oldest]
        except Exception:
            pass

    def _handle_group_text(self, pkt, rssi, meta):
        try:
            decoded = decode_group_text(pkt.payload, tuple(self._channels))
        except Exception as e:
            print("MeshCore: group decode error:", repr(e))
            decoded = None
        if not decoded:
            return False
        if self.is_blocked(decoded["sender"] or ""):
            print("MeshCore [%s] %s: (blocked sender)" % (decoded["channel"], decoded["sender"]))
            return True
        msg = {
            "ts": decoded["timestamp"],
            "sender": decoded["sender"] or "?",
            "text": decoded["text"],
            "rssi": rssi,
            "snr": pkt.snr,
            "hops": pkt.path_hash_count(),
            "incoming": True,
        }
        self._note_route(msg, pkt)
        if self._dup_message(("ch", decoded["channel"], msg["sender"], msg["text"]),
                             msg["ts"], window=CH_MAX_SENDS):
            print("MeshCore [%s] %s: (resend, already shown)" % (decoded["channel"], msg["sender"]))
            return True
        print("MeshCore [%s] %s: %s  (%s)" % (decoded["channel"], msg["sender"], msg["text"], meta))
        self._add_message(decoded["channel"], msg)
        muted = self.is_muted(decoded["channel"])
        if not muted:
            self._bump_unread(decoded["channel"])
        self._notify("message", (decoded["channel"], msg))
        if not muted:            # a muted channel keeps its messages, but stays quiet
            self._post_notification(decoded["channel"], msg)
            self._flash_leds("channel")
        if not self._note_team_answer(decoded["channel"], msg["sender"], msg["text"]) and not muted:
            self._maybe_auto_reply("ch", decoded["channel"], msg["sender"], msg["text"], pkt)
        return True

    # --- answering test messages (setting "test_reply") ----------------------- #
    def _note_team_answer(self, channel, sender, text):
        """Another badge with our answer text answered a test on this channel: drop our own
        answer to that sender, and do not answer them there for a minute (a test that reaches
        us only now, through more repeaters, is answered already)."""
        try:
            if sender == self.nickname() or not self.get_setting("test_reply"):
                return False
            name = mcbadge_autoreply.answered_by_team(text, self.get_setting("test_reply_text"))
            if name is None:
                return False
            self._auto_reply_last[("ch", channel, name)] = self._now_ms()
            before = len(self._auto_replies)
            self._auto_replies = [r for r in self._auto_replies
                                  if not (r[1] == "ch" and r[2] == channel and r[4] == name)]
            if len(self._auto_replies) < before:
                print("MeshCore: %s answered the test of %s on %s: ours is dropped"
                      % (sender, name, channel))
            return True
        except Exception as e:
            print("MeshCore: team answer:", repr(e))
            return False

    def _maybe_auto_reply(self, kind, chat, sender, text, pkt):
        """Queue an answer to a message holding the word "test" (mcbadge_autoreply): on the
        channel it came in on ("ch", channel name) or to the contact ("dm", pubkey_hex). It goes
        out some seconds later, when the repeaters are done flooding the test itself, and on a
        channel in this badge's slot, so a team mate that answers first stops it
        (_note_team_answer); once per sender and chat per minute, a few waiting at most."""
        try:
            if not self.get_setting("test_reply") or not mcbadge_autoreply.is_test(text):
                return False
            if kind == "ch" and (sender == self.nickname()
                                 or not mcbadge_autoreply.answers_on(chat)):
                return False                 # channels: only #test (not #public)
            key = (kind, chat, sender)
            last = self._auto_reply_last.get(key)
            if last is not None and self._ms_since(last) < mcbadge_autoreply.PER_SENDER_S * 1000:
                print("MeshCore: test from %s answered less than a minute ago" % sender)
                return False
            if len(self._auto_replies) >= mcbadge_autoreply.MAX_PENDING:
                print("MeshCore: too many test answers waiting, %s gets none" % sender)
                return False
            room = MAX_TEXT_LEN
            if kind == "ch":
                room = min(room, mcbadge_channel.group_text_room(self.nickname()))
            reply = mcbadge_autoreply.build_reply(
                self.get_setting("test_reply_text"), pkt.path_hash_count(),
                bytes(pkt.path or b""), pkt.path_hash_size(), snr=pkt.snr,
                direct=pkt.is_route_direct(), mention=sender if kind == "ch" else None,
                room=room)
            due = self._now_ms() + mcbadge_autoreply.reply_delay_ms(
                self.node_id(), self._rand_byte(), dm=(kind == "dm"))
            self._auto_reply_last[key] = self._now_ms()
            while len(self._auto_reply_last) > 32:
                self._auto_reply_last.pop(next(iter(self._auto_reply_last)))
            self._auto_replies.append((due, kind, chat, reply, sender))
            print("MeshCore: answering the test of %s: %s" % (sender, reply))
            return True
        except Exception as e:
            print("MeshCore: auto reply:", repr(e))
            return False

    def _auto_reply_tick(self):
        """Send a waiting answer that is due, at most one per GAP_MS."""
        if (self._auto_reply_sent_ms is not None
                and self._ms_since(self._auto_reply_sent_ms) < mcbadge_autoreply.GAP_MS):
            return
        for item in self._auto_replies:
            if self._ms_since(item[0]) >= 0:
                break
        else:
            return
        self._auto_replies.remove(item)
        _due, kind, chat, reply, _sender = item
        if not self.get_setting("test_reply"):
            return                       # switched off while it waited
        self._auto_reply_sent_ms = self._now_ms()
        if kind == "ch":
            ok, err = self.send_group_text(chat, reply), None
        else:
            ok, err = self.send_dm(chat, reply)
        if not ok:
            print("MeshCore: test answer not sent:", err or "channel or radio not ready")

    # --- unread counters (channel name / contact pubkey_hex) ---------------- #
    def _bump_unread(self, key):
        self._unread[key] = self._unread.get(key, 0) + 1

    def get_unread(self, key):
        return self._unread.get(key, 0)

    def clear_unread(self, key):
        """Called by a chat screen when it shows the messages (opened / new msg while open)."""
        if self._unread.pop(key, 0):
            self._notify("unread", key)

    # --- direct messages (1:1, X25519) ------------------------------------- #
    def _node_secret(self, node):
        """Return (and cache on the node) the 32-byte X25519 shared secret with a node.

        Needs our identity's private key and the node's public key (learned from its
        advert).  ECDH is ~0.6s on the badge, so the result is cached per node."""
        sec = node.get("secret")
        if sec is not None:
            return sec
        pub_hex = node.get("pubkey")
        _, prv = self.get_identity()
        if not prv or not pub_hex:
            return None
        try:
            import binascii
            pub = binascii.unhexlify(pub_hex.encode())
            sec = mcbadge_crypto.shared_secret(prv, pub)
            node["secret"] = sec
            return sec
        except Exception as e:
            print("MeshCore: shared_secret error:", repr(e))
            return None

    def _handle_dm(self, pkt, rssi, meta):
        """Decode an incoming TXT_MSG addressed to us -- only from an added contact.

        You must add a companion to your contact list before you can exchange DMs with
        them, so we only try to decrypt against saved contacts (never random nodes)."""
        self_hash = self.node_id()
        if self_hash is None or len(pkt.payload) < 2:
            return False
        if pkt.payload[0] != (self_hash & 0xFF):
            return False  # not addressed to us -- cheap reject before any ECDH
        src_hash = pkt.payload[1]
        candidates = self._contact_candidates(src_hash)
        if not candidates:
            return False  # sender isn't a contact -> ignore (add them first to chat)
        try:
            got = mcbadge_dm.decode_dm(pkt.payload, self_hash, candidates)
        except Exception as e:
            print("MeshCore: dm decode error:", repr(e))
            return False
        if not got:
            return False
        pub_hex = got["pubkey"].hex()
        contact = self._contacts.get(pub_hex, {})
        name = contact.get("name") or ("%02x" % got["src_hash"])
        msg = {"ts": got["timestamp"], "sender": name, "text": got["text"],
               "rssi": rssi, "snr": pkt.snr, "hops": pkt.path_hash_count(), "incoming": True}
        self._note_route(msg, pkt)
        # A resend must still be ACKED -- they are resending precisely because our ack was
        # lost -- but it must not show up in the chat a second time.
        dup = self._dup_message(("dm", pub_hex, got["text"]), msg["ts"], window=1)
        if dup:
            print("MeshCore DM <%s>: (resend, already shown -- re-acking)" % name)
        else:
            print("MeshCore DM <%s>: %s  (%s)" % (name, msg["text"], meta))
            self._add_dm(pub_hex, msg)
            self._bump_unread(pub_hex)
            self._notify("dm", (pub_hex, msg))
            self._post_dm_notification(pub_hex, name, msg)
            self._flash_leds("dm")
        try:
            self._send_ack(got, pkt)
        except Exception as e:
            print("MeshCore: send ack error:", repr(e))
        if not dup:
            self._maybe_auto_reply("dm", pub_hex, name, got["text"], pkt)
        return True

    def _contact_candidates(self, src_hash):
        """(pubkey_bytes, shared_secret) for each contact whose hash matches src_hash."""
        out = []
        try:
            import binascii
            for pub_hex, contact in self._contacts.items():
                if int(pub_hex[0:2], 16) != src_hash:
                    continue
                sec = self._node_secret(contact)
                if sec is not None:
                    out.append((binascii.unhexlify(pub_hex.encode()), sec))
        except Exception as e:
            print("MeshCore: candidate error:", repr(e))
        return out

    @staticmethod
    def _unhex(s):
        if not s:
            return None
        try:
            import binascii
            return binascii.unhexlify(s.encode())
        except Exception:
            return None

    @staticmethod
    def _rand_byte():
        try:
            import os
            return os.urandom(1)[0]
        except Exception:
            import time
            return int(time.time()) & 0xFF

    def _send_ack(self, got, pkt):
        """Acknowledge a received DM.

        A DM that reached us by FLOOD gets a PATH-return carrying the ack: that is what
        teaches the sender the route to us, so their next message can come direct. One that
        already arrived DIRECT needs no route lesson, so it gets a plain ACK -- sent back
        along the route we learned from them, or flooded if we have not learned one."""
        if pkt.is_route_flood() or not self._contacts.get(
                got["pubkey"].hex(), {}).get("path"):
            self._send_path_ack(got, pkt)
        else:
            self._send_bare_ack(got)

    def _send_bare_ack(self, got):
        contact = self._contacts.get(got["pubkey"].hex())
        route, path_raw, path = self._route(contact)
        ack6 = bytes(got["ack_hash"]) + bytes([0, self._rand_byte()])
        out = MeshCorePacket(make_header(route, PAYLOAD_TYPE_ACK), path_raw, path, ack6)
        try:
            self._remember(out.packet_hash())
        except Exception:
            pass
        self._enqueue_tx(out.to_bytes())

    def _send_path_ack(self, got, pkt):
        """Reply to a received DM with a flood PATH-return embedding its ack hash."""
        pub, _ = self.get_identity()
        if pub is None:
            return
        contact = self._contacts.get(got["pubkey"].hex())
        if contact is None:
            return
        secret = self._node_secret(contact)
        if secret is None:
            return
        ack6 = bytes(got["ack_hash"]) + bytes([0, self._rand_byte()])
        payload = mcbadge_dm.build_path_ack(secret, got["src_hash"], pub[0],
                                             pkt.path, pkt.path_len_raw, ack6)
        out = MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_PATH),
                             self._flood_len(), b"", payload)
        try:
            self._remember(out.packet_hash())   # de-dupe the repeater's echo of our ack
        except Exception:
            pass
        self._enqueue_tx(out.to_bytes())

    def _handle_path(self, pkt):
        """A PATH-return addressed to us may carry the ACK for a DM we sent -> mark delivered."""
        self_hash = self.node_id()
        if self_hash is None or len(pkt.payload) < 2:
            return False
        if pkt.payload[0] != (self_hash & 0xFF):
            return False
        candidates = self._contact_candidates(pkt.payload[1]) or self._server_candidates()
        if not candidates:
            return False
        try:
            dec = mcbadge_dm.decode_path(pkt.payload, self_hash, candidates)
        except Exception as e:
            print("MeshCore: path decode error:", repr(e))
            return False
        if not dec:
            return False
        self._learn_path(dec)
        if dec.get("ack_hash"):
            self._mark_delivered(dec["ack_hash"])
        if dec.get("extra_type") == mcbadge_req.PATH_EXTRA_RESPONSE and dec.get("extra"):
            # a server's answer to a request of ours that reached it by flood
            self._answer_in_path(dec)
        return True

    def _learn_path(self, dec):
        """A contact told us the route back to them -- send DIRECT from now on.

        This is the path our flood took to reach them, recorded hop by hop, and it is used
        verbatim: path[0] is the next hop, and each repeater that matches it pops itself off
        and forwards (Mesh.cpp). Direct routing costs a fraction of a flood's airtime, which
        on a shared channel is the difference between a resend getting through and not."""
        pub_hex = dec["pubkey"].hex()
        contact = self._contacts.get(pub_hex)
        if contact is None:
            return
        path = dec.get("path") or b""
        path_raw = dec.get("path_len_raw", len(path))
        # the same bytes can be another route: two 1-byte hops or one 2-byte hop
        if contact.get("path") == path and (not path or (contact.get("path_raw") or len(path)) == path_raw):
            return
        contact["path"] = path
        contact["path_raw"] = path_raw
        hops = dec.get("path_len_raw", 0) & 63
        if not path:
            print("MeshCore: %s is in direct range (0 hops) -- DMs stay flooded, they are "
                  "already one hop" % (contact.get("name") or pub_hex[:2]))
            return
        print("MeshCore: learned route to %s (%d hop%s) -- sending direct from now on"
              % (contact.get("name") or pub_hex[:2], hops, "" if hops == 1 else "s"))
        self._save_contacts()

    def _reset_path(self, pubkey_hex, why="failed"):
        """The direct route stopped working (or the user forgot it) -- flood again (resetPathTo)."""
        contact = self._contacts.get(pubkey_hex)
        if contact is None or not contact.get("path"):
            return
        contact["path"] = None
        contact["path_raw"] = 0
        print("MeshCore: direct route to %s %s -- back to flooding"
              % (contact.get("name") or pubkey_hex[:2], why))
        self._save_contacts()

    def _flood_len(self):
        """The path length byte of a flood we start: no hops yet, and the hash size (1..3
        bytes) the repeaters are to add per hop (path_hash_mode, as the firmware)."""
        try:
            return encode_path_len(0, int(self.get_setting("path_hash_mode")) + 1)
        except Exception:
            return encode_path_len(0)

    def _route(self, contact):
        """(route_type, path_len_raw, path) for a packet to this contact."""
        path = (contact or {}).get("path")
        if path:
            return (ROUTE_TYPE_DIRECT, (contact.get("path_raw") or len(path)), path)
        return (ROUTE_TYPE_FLOOD, self._flood_len(), b"")

    def _handle_ack(self, pkt):
        """A bare ACK packet (direct-routed) -> mark the matching sent DM delivered."""
        ack = mcbadge_dm.decode_ack(pkt.payload)
        if ack is None:
            return False
        return self._mark_delivered(ack)

    MAX_OWN_ECHO = 16

    def _note_echo(self, h, pkt=None):
        """We heard one of our own packets come back: a repeater re-flooded it. For a channel
        message that IS the delivery proof (channels have no ack), so stop retrying it. A DM
        echo proves nothing about the recipient, so those keep waiting for the real ack.

        Every copy that came by another route counts as one more repeat (F-CH-6): "heard 3x"
        under the message, and the details name the repeaters that first passed it on."""
        own = getattr(self, "_own_ch", {}).get(h)
        if own is not None and pkt is not None:
            channel, msg, routes = own
            route = bytes(pkt.path or b"")
            if route not in routes:
                routes.add(route)
                msg["echoes"] = len(routes)
                hs = pkt.path_hash_size() if hasattr(pkt, "path_hash_size") else 1
                first = route[:hs].hex() if route else ""
                via = msg.setdefault("echo_via", [])
                if first and first not in via and len(via) < 6:
                    via.append(first)
                self._dirty_channels.add(channel)
                if msg.get("confirmed"):              # the first echo notifies below
                    self._notify("message", (channel, msg))
        for rec in self._retries:
            if rec["kind"] == "ch" and rec.get("hash") == h:
                rec["msg"]["confirmed"] = True
                self._dirty_channels.add(rec["channel"])
                self._retries.remove(rec)
                print("MeshCore: channel message relayed by a repeater")
                self._notify("message", (rec["channel"], rec["msg"]))
                return

    def _retry_tick(self):
        """Resend anything that wasn't acked (DM) or relayed (channel) within RETRY_AFTER_MS."""
        for rec in list(self._retries):
            if self._ms_since(rec.get("sent_ms")) < self._retry_after_ms():
                continue
            msg = rec["msg"]
            if rec["kind"] == "ch":
                if not self._repeater_heard:
                    # No repeater is relaying around here, so there is nothing that could have
                    # confirmed it -- and a resend would only hand the neighbours who already
                    # heard it a second copy. Leave the message unmarked rather than spam.
                    self._retries.remove(rec)
                    continue
                if rec["attempt"] + 1 >= CH_MAX_SENDS:
                    self._give_up(rec)
                    continue
                rec["attempt"] += 1
                msg["attempt"] = rec["attempt"]
                self._tx_group(rec)
                print("MeshCore: no repeater echo, resending to #%s (attempt %d)"
                      % (rec["channel"], rec["attempt"] + 1))
                self._notify("message", (rec["channel"], msg))
            else:
                action, reset_path = plan_retry(rec, self._dm_attempts())
                if action == "give_up":
                    self._give_up(rec)
                    continue
                if reset_path:
                    # The last direct attempt was not acked: the route went stale (a repeater
                    # moved or died). Forget it, and start a second round that floods; the
                    # contact teaches us the new route with its next PATH return.
                    self._reset_path(rec["pubkey"])
                    rec["attempt"] = 0
                    # The attempt counter starts again, so with the same timestamp this round
                    # would send the first round's packets byte for byte, and every repeater
                    # that saw them drops them. One second later makes them new; a receiver
                    # still shows it once (DMs are de-duplicated with a 1 s window).
                    rec["ts"] += 1
                else:
                    rec["attempt"] += 1
                msg["attempt"] = rec["attempt"]
                self._tx_dm(rec)
                print("MeshCore: no ack, resending DM (attempt %d, %s)"
                      % (rec["attempt"] + 1, "direct" if rec.get("direct") else "flood"))
                self._notify("dm", (rec["pubkey"], msg))

    def _give_up(self, rec):
        """Out of attempts -- mark the message failed so the chat can show it."""
        rec["msg"]["failed"] = True
        try:
            self._retries.remove(rec)
        except ValueError:
            pass
        if rec["kind"] == "ch":
            print("MeshCore: giving up on the #%s message" % rec["channel"])
            self._notify("message", (rec["channel"], rec["msg"]))
        else:
            print("MeshCore: giving up on the DM (no ack after %d sends)" % DM_MAX_SENDS)
            self._save_history(rec["pubkey"])
            self._notify("dm", (rec["pubkey"], rec["msg"]))

    def _cancel_retry(self, msg):
        for rec in list(self._retries):
            if rec["msg"] is msg:
                self._retries.remove(rec)
                for a in rec.get("acks", ()):        # drop the other attempts' pending acks
                    self._pending_acks.pop(a, None)
                return

    def _register_pending(self, ack_hex, pubkey_hex, msg):
        self._pending_acks[ack_hex] = (pubkey_hex, msg)
        self._pending_order.append(ack_hex)
        while len(self._pending_order) > 32:
            self._pending_acks.pop(self._pending_order.pop(0), None)

    def _mark_delivered(self, ack4):
        key = ack4.hex() if hasattr(ack4, "hex") else ack4
        entry = self._pending_acks.pop(key, None)
        if not entry:
            return False
        try:
            self._pending_order.remove(key)
        except ValueError:
            pass
        pub_hex, msg = entry
        msg["delivered"] = True
        self._cancel_retry(msg)      # acked (possibly for an earlier attempt) -> stop resending
        print("MeshCore: DM delivered (ack %s)" % key)
        self._save_history(pub_hex)
        self._notify("dm", (pub_hex, msg))
        return True

    def send_dm(self, pubkey_hex, text):
        """Encrypt + send a direct text message to a contact. Returns (ok, err)."""
        text = (text or "").strip()
        err = check_text(text) or self._tx_ready()
        if err:
            return (False, err)
        pub, prv = self.get_identity()
        if pub is None:
            return (False, "no identity -- generate one first")
        contact = self._contacts.get(pubkey_hex)
        if contact is None:
            return (False, "not a contact -- add them first")
        secret = self._node_secret(contact)
        if secret is None:
            return (False, "no shared secret")
        try:
            import binascii
            import time
            ts = self.now_s() or mcbadge_clock.wall_s()
            dst_hash = binascii.unhexlify(pubkey_hex.encode())[0]
        except Exception as e:
            print("MeshCore: dm encode error:", repr(e))
            return (False, str(e))
        msg = {"ts": ts, "sender": self.nickname(), "text": text, "rssi": None,
               "incoming": False, "ack": None, "delivered": False,
               "attempt": 0, "failed": False}
        rec = {"kind": "dm", "pubkey": pubkey_hex, "msg": msg, "text": text, "ts": ts,
               "secret": secret, "pub": pub, "dst_hash": dst_hash, "attempt": 0, "acks": []}
        try:
            self._tx_dm(rec)
        except Exception as e:
            print("MeshCore: dm encode error:", repr(e))
            return (False, str(e))
        self._add_dm(pubkey_hex, msg)
        self._retries.append(rec)          # resent by _retry_tick if no ACK comes back
        self._notify("dm", (pubkey_hex, msg))
        return (True, None)

    def _tx_dm(self, rec):
        """Build and queue one attempt of a DM. Same text and same timestamp every time --
        only the 2-bit attempt counter differs, which is what makes the packet hash (and the
        expected ack, which is hashed over the flags byte) fresh, so repeaters will actually
        re-flood it. Every attempt's ack stays registered: a late ack for an earlier attempt
        still proves delivery."""
        payload, expected_ack = mcbadge_dm.encode_dm(
            rec["secret"], rec["pub"], rec["dst_hash"], rec["text"], rec["ts"],
            attempt=rec["attempt"])
        route, path_raw, path = self._route(self._contacts.get(rec["pubkey"]))
        rec["direct"] = (route == ROUTE_TYPE_DIRECT)
        pkt = MeshCorePacket(make_header(route, PAYLOAD_TYPE_TXT_MSG),
                             path_raw, path, payload)
        try:
            self._remember(pkt.packet_hash())   # de-dupe the repeater's echo of our own DM
        except Exception:
            pass
        ack_hex = expected_ack.hex()
        rec["acks"].append(ack_hex)
        rec["msg"]["ack"] = ack_hex
        self._register_pending(ack_hex, rec["pubkey"], rec["msg"])
        self._enqueue_tx(pkt.to_bytes())   # worker transmits in the next RX gap
        rec["sent_ms"] = self._now_ms()

    def _add_dm(self, pubkey_hex, msg):
        lst = self._dm_messages.setdefault(pubkey_hex, [])
        lst.append(msg)
        limit = self._max_messages()
        while len(lst) > limit:
            del lst[0]
        self._save_history(pubkey_hex)   # persist per-contact chat history

    def get_dm_messages(self, pubkey_hex):
        return list(self._dm_messages.get(pubkey_hex, []))

    # --- contacts (persisted) ---------------------------------------------- #
    def get_contacts(self):
        """The saved contact list -- the ONLY nodes we can chat with. Favorites first."""
        return sorted(self._contacts.values(),
                      key=lambda c: (1 if c.get("fav") else 0, c.get("seq", 0),
                                     c.get("name") or ""), reverse=True)

    def is_favorite(self, pubkey_hex):
        return bool((self._contacts.get(pubkey_hex) or {}).get("fav"))

    def set_favorite(self, pubkey_hex, on=True):
        """(Un)mark a contact as a favorite: it sorts first and is never cleaned up (F-CT-2)."""
        c = self._contacts.get(pubkey_hex)
        if c is None:
            return False
        c["fav"] = bool(on)
        self._save_contacts()
        self._notify("contacts", pubkey_hex)
        return True

    def get_contact(self, pubkey_hex):
        return self._contacts.get(pubkey_hex)

    def is_contact(self, pubkey_hex):
        return pubkey_hex in self._contacts

    def get_learned_companions(self):
        """Nodes heard via advert this session (RAM only), most recently heard first. Add a
        chat node -> it becomes a persisted contact you can chat with."""
        return self.get_discovered()

    def get_discovered(self):
        return sorted(self._nodes.values(), key=lambda n: n.get("seq", 0), reverse=True)

    @staticmethod
    def since_heard(node):
        """Seconds since a discovered node was last heard, or None."""
        t = (node or {}).get("heard_ms")
        if t is None:
            return None
        try:
            import time
            d = time.ticks_diff(MeshCoreManager._now_ms(), t)    # also across the ticks wrap
        except Exception:
            d = MeshCoreManager._now_ms() - t
        return max(0, d) // 1000

    def add_contact(self, pubkey_hex, name=None, node_type=ADV_TYPE_CHAT):
        """Add a learned companion (or explicit pubkey) to the saved contact list."""
        if not pubkey_hex or len(pubkey_hex) != 64:
            return (False, "invalid public key")
        if pubkey_hex in self._contacts:
            return (True, None)  # already a contact
        limit = self.get_setting("max_contacts")
        if len(self._contacts) >= limit:
            if not getattr(self, "_full_noted", False):
                self._full_noted = True          # F-CT-6: say it once, not for every advert
                self._notify("contacts_full", limit)
            return (False, "the contact list is full (%d): remove one first" % limit)
        self._full_noted = False
        node = self._nodes.get(pubkey_hex, {})
        if not node_type or node_type == ADV_TYPE_CHAT:
            node_type = node.get("type", ADV_TYPE_CHAT)   # the type it advertised, if any
        if not name:
            name = node.get("name") or pubkey_hex[0:2]
        self._contacts[pubkey_hex] = {
            "pubkey": pubkey_hex,
            "id": pubkey_hex[0:2],
            "name": name,
            "type": node_type,
            "type_name": ADV_TYPE_NAMES.get(node_type, "chat"),
            "secret": None,
            "rssi": node.get("rssi"),
            "seq": node.get("seq", 0),
        }
        self._dm_messages.setdefault(pubkey_hex, [])
        self._save_contacts()
        self._spawn_secret_precompute()   # derive the X25519 secret off the UI thread
        self._notify("contacts", None)
        return (True, None)

    def _forget_dm(self, pubkey_hex):
        """Stop everything still in flight for a contact: its unacked sends and the acks
        they are waiting for. Without this a removed contact's DM kept being resent (and
        came out as an undecodable TXT_MSG) until it ran out of attempts."""
        for rec in list(self._retries):
            if rec["kind"] == "dm" and rec["pubkey"] == pubkey_hex:
                self._retries.remove(rec)
        for ack_hex in [a for a, (p, _) in self._pending_acks.items() if p == pubkey_hex]:
            self._pending_acks.pop(ack_hex, None)
            try:
                self._pending_order.remove(ack_hex)
            except ValueError:
                pass

    def remove_contact(self, pubkey_hex):
        if pubkey_hex not in self._contacts:
            return False
        del self._contacts[pubkey_hex]
        self._dm_messages.pop(pubkey_hex, None)
        self._unread.pop(pubkey_hex, None)
        self._forget_dm(pubkey_hex)    # a DM still waiting for its ack must not be resent
        self._save_contacts()
        self._delete_history(pubkey_hex)   # drop the stored chat history too
        self._notify("contacts", None)
        return True

    # --- contact / history persistence (SharedPreferences) ----------------- #
    def _load_contacts(self):
        try:
            p = self._prefs()
            saved = p.get_dict("contacts", {}) or {}
            # Until 0.9.3 the DM histories lived in the preferences file: move them to their
            # own files once (atomic, and no longer rewritten with every setting).
            histories = p.get_dict("dm_history", {}) or {}
        except Exception as e:
            print("MeshCore: load contacts error:", repr(e))
            saved, histories = {}, {}
        for pub_hex, entry in saved.items():
            try:
                self._contacts[pub_hex] = {
                    "pubkey": pub_hex,
                    "id": pub_hex[0:2],
                    "name": entry.get("name") or pub_hex[0:2],
                    "type": entry.get("type", ADV_TYPE_CHAT),
                    "type_name": ADV_TYPE_NAMES.get(entry.get("type", ADV_TYPE_CHAT), "chat"),
                    "fav": bool(entry.get("fav", False)),
                    "secret": None,
                    "rssi": None,
                    "seq": 0,
                    "path": self._unhex(entry.get("path")),
                    "path_raw": entry.get("path_raw", 0),
                }
                if pub_hex in histories:
                    self._dm_messages[pub_hex] = list(histories.get(pub_hex) or [])
                    self._store.save("dm-" + pub_hex, self._dm_messages[pub_hex])
                else:
                    self._dm_messages[pub_hex] = list(self._store.load("dm-" + pub_hex, []) or [])
            except Exception as e:
                print("MeshCore: skipping bad contact %r: %s" % (pub_hex, e))
        if histories:
            try:
                with _PrefsEdit() as (_, ed):
                    ed.put_dict("dm_history", {})     # empty: not moved again
                print("MeshCore: %d DM histories moved to their own files" % len(histories))
            except Exception as e:
                print("MeshCore: DM history move error:", repr(e))

    def _save_contacts(self):
        try:
            data = {}
            for h, c in self._contacts.items():
                entry = {"name": c["name"], "type": c.get("type", ADV_TYPE_CHAT)}
                if c.get("fav"):
                    entry["fav"] = True
                path = c.get("path")
                if path:                                  # the learned direct route
                    entry["path"] = path.hex()
                    entry["path_raw"] = c.get("path_raw") or len(path)
                data[h] = entry
            with _PrefsEdit() as (_, ed):
                ed.put_dict("contacts", data)
        except Exception as e:
            print("MeshCore: save contacts error:", repr(e))

    def _save_history(self, pubkey_hex):
        """Mark a contact's DM history dirty; the worker coalesces the flash write (see
        _flush_dirty_history). Avoids an O(n) full-list commit on every message AND its ACK,
        and reduces flash wear. Writes immediately if there's no worker to coalesce."""
        if pubkey_hex not in self._contacts:
            return  # only contacts' history is stored
        self._dirty_history.add(pubkey_hex)
        if not self._worker_running:
            self._flush_dirty_history()

    def _flush_dirty_history(self):
        """Persist any contacts whose DM history changed since the last flush."""
        if not self._dirty_history:
            return
        pending = list(self._dirty_history)
        self._dirty_history.clear()
        for pub_hex in pending:
            if pub_hex not in self._contacts:
                continue
            self._store.save("dm-" + pub_hex, self._dm_messages.get(pub_hex, []))

    def _delete_history(self, pubkey_hex):
        self._dirty_history.discard(pubkey_hex)
        self._store.remove("dm-" + pubkey_hex)

    def _post_new_node_notification(self, name, hops):
        """F-NT-3, off by default: a chat node heard for the first time since the start. One
        notification that each new node replaces, so a busy camp mesh cannot flood the list."""
        if not self.get_setting("notify_new_node"):
            return
        self._new_nodes_seen = getattr(self, "_new_nodes_seen", 0) + 1
        try:
            from mpos import Notification, NotificationManager, get_foreground_app
        except Exception:
            return
        try:
            if get_foreground_app() == MESHCORE_APP or self.in_quiet_hours():
                return
            more = self._new_nodes_seen - 1
            NotificationManager.notify(Notification(
                notification_id="meshcore-newnode",
                title="New node: %s" % name,
                text="%s%s" % ("direct" if not hops else "%d hop%s away" % (hops, "" if hops == 1 else "s"),
                               ", and %d more since the start" % more if more else ""),
                intent=None,
                app_fullname=MESHCORE_APP,
            ))
        except Exception as e:
            print("MeshCore: new node notify error:", repr(e))

    def _post_dm_notification(self, pubkey_hex, name, msg):
        """Notify for an incoming DM unless the app is foreground (mirrors channels)."""
        try:
            from mpos import Notification, NotificationManager, get_foreground_app
        except Exception:
            return
        try:
            if get_foreground_app() == MESHCORE_APP or self.in_quiet_hours():
                return
            intent = None
            try:
                if INTENT_FACTORY is not None:
                    intent = INTENT_FACTORY("dm", pubkey_hex)
            except Exception as e:
                print("MeshCore: dm intent error:", repr(e))
            text = msg.get("text", "")
            if len(text) > 80:
                text = text[:77] + "..."
            NotificationManager.notify(Notification(
                notification_id="meshcore-dm:%s" % pubkey_hex,
                title="DM %s" % name,
                text=text,
                intent=intent,
                app_fullname=MESHCORE_APP,
            ))
        except Exception as e:
            print("MeshCore: dm notify error:", repr(e))

    def _post_notification(self, channel_name, msg):
        """Raise a system notification for an incoming message, unless the MeshCore app
        is currently in the foreground.  This is what surfaces messages received in the
        background (app closed / on the home screen) so they aren't missed."""
        try:
            from mpos import Notification, NotificationManager, get_foreground_app
        except Exception as e:
            print("MeshCore: notifications unavailable:", repr(e))
            return
        try:
            if get_foreground_app() == MESHCORE_APP or self.in_quiet_hours():
                return  # user is already in the app (or it is quiet hours: no buzzer)
            # Best-effort tap-to-open the channel; falls back to no intent if the UI
            # module isn't importable yet (e.g. app never opened this session).
            intent = None
            try:
                if INTENT_FACTORY is not None:
                    intent = INTENT_FACTORY("channel", channel_name)
            except Exception as e:
                print("MeshCore: intent error:", repr(e))
            text = "%s: %s" % (msg.get("sender", "?"), msg.get("text", ""))
            if len(text) > 80:
                text = text[:77] + "..."
            NotificationManager.notify(Notification(
                notification_id="meshcore:%s" % channel_name,
                title=channel_name if channel_name.startswith("#") else "# " + channel_name,
                text=text,
                intent=intent,
                app_fullname=MESHCORE_APP,
            ))
        except Exception as e:
            print("MeshCore: notify error:", repr(e))

    def _log(self, record):
        self._packets.insert(0, record)
        if len(self._packets) > MAX_PACKETS:
            self._packets.pop()
        self._notify("packet", record)

    def _add_message(self, channel_name, msg):
        lst = self._messages.setdefault(channel_name, [])
        lst.append(msg)
        limit = self._max_messages()
        while len(lst) > limit:
            del lst[0]
        self._dirty_channels.add(channel_name)

    # --- send --------------------------------------------------------------- #
    def send_group_text(self, channel_name, text):
        ch = self.get_channel(channel_name)
        if ch is None or check_text(text, self.nickname()) or self._tx_ready():
            return False
        text = text.strip()
        try:
            import time
            ts = self.now_s() or mcbadge_clock.wall_s()
        except Exception:
            ts = 0
        # reflect our own message locally right away (the actual TX happens shortly)
        msg = {"ts": ts, "sender": self.nickname(), "text": text, "rssi": None,
               "incoming": False, "attempt": 0, "confirmed": False, "failed": False}
        rec = {"kind": "ch", "channel": channel_name, "ch": ch, "msg": msg, "text": text,
               "ts": ts, "attempt": 0}
        self._tx_group(rec)
        self._add_message(channel_name, msg)
        self._retries.append(rec)          # resent by _retry_tick if no repeater echoes it
        self._notify("message", (channel_name, msg))
        return True

    def _tx_group(self, rec):
        """Build and queue one attempt of a channel message. Group messages have no attempt
        field and no ack, so a resend varies the timestamp instead -- MeshCore calls it
        "mostly an extra blob to help make packet_hash unique". The text is untouched, so it
        stays the same message. We remember our own packet hash: hearing it come back means a
        repeater re-flooded it, which is the only delivery proof a channel offers."""
        payload = encode_group_text(rec["ch"], self.nickname(), rec["text"],
                                    rec["ts"] + rec["attempt"])
        pkt = MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_GRP_TXT),
                             self._flood_len(), b"", payload)
        try:
            rec["hash"] = pkt.packet_hash()
            self._remember(rec["hash"])
        except Exception:
            rec["hash"] = None
        if rec["hash"] is not None:
            own = getattr(self, "_own_ch", None)
            if own is None:
                own = self._own_ch = {}
            while len(own) >= self.MAX_OWN_ECHO:
                own.pop(next(iter(own)))
            own[rec["hash"]] = (rec["channel"], rec["msg"], set())
        # worker transmits in the next RX gap, with the channel's own scope if it has one
        self._enqueue_tx(pkt.to_bytes(), scope=self.channel_scope(rec["channel"]))
        rec["sent_ms"] = self._now_ms()

    def _time_on_air_ms(self, payload_len):
        """LoRa time-on-air (ms) for the radio parameters in use (preset or custom): used to
        blind-wait a TX to completion without touching SPI (see _transmit)."""
        r = self._settings.radio()
        return mcbadge_presets.time_on_air_ms(payload_len, r["sf"], r["bw"], r["cr"],
                                               preamble=16, crc=True)

    def _transmit(self, raw):
        if simulation_mode:
            print("MeshCoreManager: SIM TX %s" % raw.hex())
            return True
        if not self._radio_ready or self._radio is None:
            # Guard: send() needs the radio in non-blocking mode (setBlockingCallback ran);
            # transmitting before bring-up completes fails with "no attribute 'blocking'".
            print("MeshCoreManager: cannot TX, radio not ready")
            return False
        import time
        # Is the chip there? A transmit to a silent chip does not fail fast: the driver blocks
        # in its SPI command timeout, minutes long, with this thread (and so the watchdog, which
        # lives here) stuck inside. Measured on a badge: two packets queued, the radio deaf for
        # minutes, then ERR_SPI_CMD_TIMEOUT. So ask first, and leave the packet queued.
        paused = self._quiet_display()
        self._radio_lock.acquire()
        silent = True
        try:
            silent = (self._radio.getStatus() == 0x00)
        except Exception:
            silent = True                  # no answer at all
        finally:
            self._radio_lock.release()
            if silent:
                self._unquiet_display(paused)
        if silent:
            self._silent_tx += 1
            self._tx_silent = True
            print("MeshCoreManager: chip silent, packet left queued (%d)" % len(self._tx_queue))
            # Tell the watchdog now rather than on its next round, without waiting out a
            # back-off grown by earlier failures: a queued packet is waiting for this radio.
            self._rx_bad = max(self._rx_bad, 1)
            self._last_reinit_ms = None
            return False
        ok = False
        self._radio_lock.acquire()
        try:
            # RF switch: GPIO46 HIGH = RX path, LOW = TX path. Route the antenna to the
            # PA for the duration of the transmit, or nothing radiates.
            if self._rf_sw is not None:
                self._rf_sw.value(0)
            _, result = self._radio.send(raw)   # non-blocking: returns immediately
            print("MeshCoreManager: TX result %s"
                  % mcbadge_radio.status_name(self._radio, result))
            # The chip is on its own now: no SPI until the airtime is over, so the screen may
            # refresh again during the wait (almost a second per packet).
            self._unquiet_display(paused)
            paused = False
            # Wait out the airtime with NO SPI whatsoever. send() is non-blocking, so we must
            # wait before re-arming RX -- but polling getIrqStatus() during TX collides with
            # the LCD's DMA on the shared SPI bus 2 and WEDGES the radio (GetStatus -> 0x00).
            # So we blind-sleep the computed time-on-air (a fixed 900 ms was too short for long
            # packets like adverts, which then re-armed RX mid-TX -> standby/deaf).
            time.sleep_ms(self._time_on_air_ms(len(raw)) + 120)
            ok = (result == 0)
            if ok:
                self._last_tx_ms = self._now_ms()
                self._tx_count += 1
        except Exception as e:
            print("MeshCoreManager: TX exception:", repr(e))
        finally:
            # Antenna back to the RX path, clear any latched IRQ, then re-arm receive.
            if not paused:
                paused = self._quiet_display()
            if self._rf_sw is not None:
                self._rf_sw.value(1)
            try:
                self._radio.clearIrqStatus()
            except Exception:
                pass
            try:
                self._radio.startReceive()
            except Exception:
                pass
            self._radio_lock.release()
            self._unquiet_display(paused)
        return ok

    # --- time, when the badge has no clock of its own ----------------------- #
    _up_state = None                  # (last ticks_ms, milliseconds counted)

    def _uptime_s(self):
        """Seconds since the start, also past the wrap of ticks_ms (2^30 ms, 12.4 days): each
        call adds the ticks since the previous one. One tuple, replaced in one assignment, so
        threads calling this at the same time only lose a few milliseconds."""
        now = self._now_ms()
        st = self._up_state
        if st is None:
            self._up_state = (now, now)          # ticks_ms starts near 0 at boot
            return now // 1000
        try:
            import time
            d = time.ticks_diff(now, st[0])
        except Exception:
            d = now - st[0]
        total = st[1] + max(0, d)
        self._up_state = (now, total)
        return total // 1000

    def now_s(self):
        """The real time as an epoch, or None when the badge does not know it (no WiFi, and no
        adverts heard yet from a node that does)."""
        return self._clock.now(self._wall_s(), self._uptime_s())

    @staticmethod
    def _wall_s():
        """The platform clock in Unix seconds: the real time once the OS synced it, else a time
        in 2000 (an uptime)."""
        return mcbadge_clock.wall_s()

    def _learn_clock(self, advert_ts, source=None):
        try:
            if self._clock.observe(advert_ts, self._uptime_s(), self._wall_s(), source):
                print("MeshCore: the time is now known from adverts")
                self._notify("clock", None)
        except Exception as e:
            print("MeshCore: clock error:", repr(e))

    def set_clock(self, epoch):
        """The time from a trusted source (the paired phone app). True when taken."""
        if self._clock.set(epoch, self._uptime_s()):
            print("MeshCore: the time is now set by the phone")
            self._notify("clock", None)
            return True
        return False

    def in_quiet_hours(self):
        """True between quiet_start and quiet_end (the setting; equal = off). Needs the time."""
        try:
            now = self.now_s()
            if now is None:
                return False
            return mcbadge_settings.in_quiet_hours(self.get_setting("quiet_start"),
                                                    self.get_setting("quiet_end"),
                                                    mcbadge_clock.local(now)[3])
        except Exception:
            return False

    # --- channels: options, mute, rename, retention -------------------------- #
    def get_channel_opt(self, name, key, default=None):
        try:
            return ((self._prefs().get_dict("channel_opts", {}) or {}).get(name) or {}).get(key, default)
        except Exception:
            return default

    @staticmethod
    def _clean_channel_opt(key, value):
        """A channel option as it is stored, or ValueError (an imported file is not trusted)."""
        if key == "muted":
            return bool(value)
        if key == "retention_d":
            if value is None or value == "":
                return None
            days = int(value)                    # also "7" from a hand-edited file
            if not 0 <= days <= 3650:
                raise ValueError("retention: 0 to 3650 days")
            return days
        if key == "scope":
            if value is None:
                return ""
            if not isinstance(value, str) or len(value) > 32:
                raise ValueError("scope: a short region name")
            return value
        raise ValueError("unknown channel option %r" % (key,))

    def set_channel_opt(self, name, key, value):
        """A per-channel option in the preferences: muted, retention_d, scope. Returns (ok, err)."""
        try:
            value = self._clean_channel_opt(key, value)
        except (ValueError, TypeError) as e:
            return (False, str(e))
        try:
            with _PrefsEdit() as (p, ed):
                opts = dict(p.get_dict("channel_opts", {}) or {})
                entry = dict(opts.get(name) or {})
                entry[key] = value
                opts[name] = entry
                ed.put_dict("channel_opts", opts)
        except Exception as e:
            print("MeshCore: channel option error:", repr(e))
            return (False, str(e))
        self._notify("channels", name)
        return (True, None)

    def is_muted(self, name):
        return bool(self.get_channel_opt(name, "muted", False))

    def set_muted(self, name, on):
        return self.set_channel_opt(name, "muted", bool(on))

    def retention_days(self, name=None):
        """Days a channel's messages are kept (its own value, else the global one). 0 = always."""
        try:
            own = int(self.get_channel_opt(name, "retention_d", None) or 0)
        except (ValueError, TypeError):
            own = 0                              # a damaged value: the global one applies
        return own or self.get_setting("retention_d")

    def rename_channel(self, old, new):
        """Rename a private channel (its name is only a label). Returns (ok, err)."""
        new = (new or "").strip()
        ch = self.get_channel(old)
        if ch is None or ch.kind != "private":
            return (False, "only a private channel can be renamed: a #channel's name is its key")
        if not new or new.startswith("#") or len(new) > 23:
            return (False, "a name of 1 to 23 characters, without #")
        if self.get_channel(new) is not None or self.get_channel("#" + new) is not None:
            return (False, "there already is a channel called '%s'" % new)
        ch.name = new
        if old in self._messages:
            self._messages[new] = self._messages.pop(old)
        if self.get_unread(old):
            self._unread[new] = self._unread.pop(old)
        if old in self._dirty_channels:
            self._dirty_channels.discard(old)
            self._dirty_channels.add(new)
        self._store.save("ch-" + new, self._messages.get(new, []))
        self._store.remove("ch-" + old)
        try:
            with _PrefsEdit() as (p, ed):
                opts = dict(p.get_dict("channel_opts", {}) or {})
                if old in opts:
                    opts[new] = opts.pop(old)
                    ed.put_dict("channel_opts", opts)
        except Exception as e:
            print("MeshCore: channel option move error:", repr(e))
        self._save_channels()
        self._notify("channels", None)
        return (True, None)

    def apply_retention(self, now_s=None):
        """Drop messages older than the retention. A message's age only counts when both it and
        now have a real time (see now_s): with an unset clock every timestamp would look
        ancient, and the first start after a reboot would empty every chat."""
        now_s = now_s if now_s is not None else self.now_s()
        if now_s is None:
            return 0
        dropped = 0
        for name in list(self._messages):
            days = self.retention_days(name)
            if not days:
                continue
            msgs = self._messages[name]
            keep = [m for m in msgs if not mcbadge_clock.is_real(m.get("ts"))
                    or m["ts"] >= now_s - days * 86400]
            if len(keep) != len(msgs):
                self._messages[name] = keep
                dropped += len(msgs) - len(keep)
                self._dirty_channels.add(name)
        days = self.get_setting("retention_d")
        if days:
            for pub in list(self._dm_messages):
                msgs = self._dm_messages[pub]
                keep = [m for m in msgs if not mcbadge_clock.is_real(m.get("ts"))
                        or m["ts"] >= now_s - days * 86400]
                if len(keep) != len(msgs):
                    self._dm_messages[pub] = keep
                    dropped += len(msgs) - len(keep)
                    self._dirty_history.add(pub)
        if dropped:
            self._last_hist_flush_ms = 0      # write the shortened histories now
            print("MeshCore: retention removed %d messages" % dropped)
            self._notify("message", None)
        return dropped

    def _maybe_apply_retention(self):
        now = self._now_ms()
        if self._next_retention_ms is None:
            self._next_retention_ms = now + 6 * 3600 * 1000   # (re)try in 6 h: the clock may come
            return
        if self._ms_since(self._next_retention_ms) >= 0:
            self._next_retention_ms = now + 6 * 3600 * 1000
            try:
                self.apply_retention()
            except Exception as e:
                print("MeshCore: retention error:", repr(e))

    # --- blocked senders ----------------------------------------------------- #
    def is_blocked(self, sender):
        return bool(sender) and sender in (self.get_setting("blocked_senders") or [])

    def set_blocked(self, sender, on):
        """(Un)block a sender name on channels. Returns (ok, err)."""
        names = list(self.get_setting("blocked_senders") or [])
        sender = (sender or "").strip()
        if on and sender and sender not in names:
            names.append(sender)
        if not on and sender in names:
            names.remove(sender)
        return self.set_setting("blocked_senders", names)

    # --- a sent DM: send it again, or give up on it -------------------------- #
    def pending_dm(self, msg):
        """The retry record of one of our own DM messages, or None (acked, failed or given up)."""
        for rec in self._retries:
            if rec["kind"] == "dm" and rec["msg"] is msg:
                return rec
        return None

    def give_up_dm(self, pubkey_hex, msg):
        """Stop waiting for the ack of one of our DMs (F-DM-3)."""
        rec = self.pending_dm(msg)
        if rec is None:
            return False
        self._give_up(rec)
        return True

    def resend_dm(self, pubkey_hex, text):
        """Send a text again as a new message. Returns (ok, err)."""
        return self.send_dm(pubkey_hex, text)

    # --- routes by hand, and TRACE (F-CT-5, F-RP-4) ---------------------------- #
    def set_contact_path(self, pubkey_hex, text):
        """Set the route to a contact by hand: "72b5,8454" (nearest repeater first), all hops of
        the same size; "" forgets it. Returns (ok, err)."""
        c = self._contacts.get(pubkey_hex)
        if c is None:
            return (False, "not a contact")
        try:
            path, size = mcbadge_trace.parse_route_text(text)
        except ValueError as e:
            return (False, str(e))
        if not path:
            self.reset_path(pubkey_hex)
            return (True, None)
        c["path"] = path
        c["path_raw"] = encode_path_len(len(path) // size, size)
        self._save_contacts()
        self._notify("contacts", pubkey_hex)
        return (True, None)

    def contact_route_text(self, pubkey_hex):
        c = self._contacts.get(pubkey_hex) or {}
        if not c.get("path"):
            return ""
        return mcbadge_trace.format_route(c["path"], ((c.get("path_raw") or 0) >> 6) + 1)

    def send_trace(self, hashes, size, label=""):
        """Send a TRACE that visits these repeater hashes in order. Returns (ok, err, tag)."""
        problem = self._tx_ready()
        if problem:
            return (False, problem, None)
        if not hashes:
            return (False, "no repeaters to trace", None)
        import os
        tag = int.from_bytes(os.urandom(4), "little")
        payload = mcbadge_trace.encode_trace(tag, 0, hashes, size)
        pkt = MeshCorePacket(make_header(ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_TRACE),
                             encode_path_len(0), b"", payload)
        self._traces = getattr(self, "_traces", {})
        if len(self._traces) > 8:
            self._traces.pop(next(iter(self._traces)))
        self._traces[tag] = {"label": label, "sent_ms": self._now_ms(), "result": None}
        try:
            self._remember(pkt.packet_hash())
        except Exception:
            pass
        self._enqueue_tx(pkt.to_bytes())
        print("MeshCore: trace %08x sent (%s)" % (tag, label or mcbadge_trace.format_route(hashes, size)))
        return (True, None, tag)

    def trace_contact(self, pubkey_hex):
        """Ping a contact's route: out to its last repeater and back (F-CT-5)."""
        c = self._contacts.get(pubkey_hex) or {}
        if not c.get("path"):
            return (False, "no route to ping: the contact is reached by flooding", None)
        hs = ((c.get("path_raw") or 0) >> 6) + 1
        hashes, size = mcbadge_trace.round_trip(c["path"], hs)
        return self.send_trace(hashes, size, c.get("name") or pubkey_hex[:2])

    def trace_server(self, pubkey_hex):
        """Trace to a repeater in direct range and back (F-RP-4); along its route if one is known."""
        e = self._managed.get(pubkey_hex) or {}
        own = bytes.fromhex(pubkey_hex[:4])
        path = e.get("path") or b""
        if path:
            hs = ((e.get("path_raw") or 0) >> 6) + 1
            hashes, size = mcbadge_trace.round_trip(bytes(path) + own[:hs], hs)
        else:
            hashes, size = own, 2
        return self.send_trace(hashes, size, e.get("name") or self.name_by_prefix(pubkey_hex)
                               or pubkey_hex[:2])

    # --- active discovery (F-CT-7) ------------------------------------------- #
    def discover_repeaters(self):
        """Ask the repeaters in direct range to answer (CONTROL, zero-hop). The answers come
        in over a few seconds, as the "discover" event. Returns (ok, err)."""
        problem = self._tx_ready()
        if problem:
            return (False, problem)
        import os
        tag = int.from_bytes(os.urandom(4), "little")
        pkt = MeshCorePacket(make_header(ROUTE_TYPE_DIRECT, PAYLOAD_TYPE_CONTROL),
                             encode_path_len(0), b"", mcbadge_req.encode_discover_req(tag))
        self._discover = {"tag": tag, "sent_ms": self._now_ms(), "found": {}}
        try:
            self._remember(pkt.packet_hash())
        except Exception:
            pass
        self._enqueue_tx(pkt.to_bytes())
        print("MeshCore: discover sent (tag %08x)" % tag)
        self._notify("discover", None)
        return (True, None)

    def discovered(self):
        """[{"pubkey", "name", "type", "snr_in", "snr_out", "rssi"}], best heard first; and
        whether we are still within the time answers can come."""
        d = getattr(self, "_discover", None)
        if not d:
            return ([], False)
        found = sorted(d["found"].values(), key=lambda r: -(r.get("snr_out") or -99))
        waiting = self._ms_since(d["sent_ms"]) < mcbadge_req.DISCOVER_WAIT_MS
        return (found, waiting)

    def _handle_control(self, pkt):
        if pkt.path_hash_count() or not pkt.payload or not (pkt.payload[0] & 0x80):
            return False                     # only zero-hop control data is meant for us
        d = getattr(self, "_discover", None)
        r = mcbadge_req.parse_discover_resp(pkt.payload)
        if r is None or not d or r["tag"] != d["tag"]:
            return False
        if self._ms_since(d["sent_ms"]) > mcbadge_req.DISCOVER_WAIT_MS:
            return False
        r["snr_out"] = pkt.snr
        r["rssi"] = getattr(pkt, "rssi", None)
        r["name"] = self.name_by_prefix(r["pubkey"], include_self=False)
        d["found"][r["pubkey"]] = r
        print("MeshCore: discover answer from %s (heard us at SNR %.1f)" % (
            r["name"] or r["pubkey"][:4], r["snr_in"]))
        self._notify("discover", r["pubkey"])
        return True

    def trace_result(self, tag):
        """None while waiting; else {"lines", "snrs", ...}."""
        return (getattr(self, "_traces", {}).get(tag) or {}).get("result")

    def _handle_trace(self, pkt):
        if not pkt.is_route_direct():
            return False
        d = mcbadge_trace.parse_trace(pkt.payload, pkt.path)
        traces = getattr(self, "_traces", {})
        if d is None or d["tag"] not in traces or not d["done"]:
            return False
        t = traces[d["tag"]]
        if t["result"] is not None:
            return True                                    # a second copy
        d["final_snr"] = pkt.snr
        d["ms"] = self._ms_since(t["sent_ms"])
        d["lines"] = mcbadge_trace.format_trace(
            d, lambda h: self.name_by_prefix(h, include_self=False), pkt.snr)
        t["result"] = d
        print("MeshCore: trace %08x back after %s ms: %s" % (d["tag"], d["ms"], "; ".join(d["lines"])))
        self._notify("trace", d["tag"])
        return True

    def reset_path(self, pubkey_hex):
        """Forget the learned route to a contact: the next DM floods, and the contact teaches
        the route again with its PATH-return."""
        self._reset_path(pubkey_hex, "forgotten")
        self._notify("contacts", pubkey_hex)

    # --- search (F-UX-5) ------------------------------------------------------ #
    def search_messages(self, query, limit=40):
        """Messages whose text or sender contains every word of query (case ignored), over
        every channel and contact chat, newest first: [{"key", "kind", "title", "ts", "sender",
        "text", "incoming"}]. Only what is kept on the badge is searched."""
        words = [w for w in (query or "").lower().split() if w]
        if not words:
            return []
        hits = []

        def scan(key, kind, title, msgs):
            for i, msg in enumerate(msgs):
                text = msg.get("text") or ""
                sender = (msg.get("sender") or "") if msg.get("incoming") else "me"
                hay = (text + " " + sender).lower()
                if all(w in hay for w in words):
                    hits.append({"key": key, "kind": kind, "title": title, "ts": msg.get("ts") or 0,
                                 "sender": sender, "text": text, "incoming": bool(msg.get("incoming")),
                                 "order": i})

        for name, msgs in self._messages.items():
            if self.get_channel(name) is not None:
                scan(name, "channel", name, msgs)
        for pub, msgs in self._dm_messages.items():
            c = self._contacts.get(pub)
            if c is not None:
                scan(pub, "dm", c.get("name") or pub[:2], msgs)
        hits.sort(key=lambda h: (h["ts"], h["order"]), reverse=True)
        return hits[:limit]

    # --- drafts (F-UX-4) ------------------------------------------------------ #
    def get_draft(self, key):
        """The unsent text of a chat (a channel name or a contact's key), kept while the badge
        runs: leaving a chat does not throw away what you were typing."""
        return (getattr(self, "_drafts", None) or {}).get(key) or ""

    def set_draft(self, key, text):
        drafts = getattr(self, "_drafts", None)
        if drafts is None:
            drafts = self._drafts = {}
        text = (text or "").strip() and (text or "")
        if text:
            changed = drafts.get(key) != text
            drafts[key] = text
        else:
            changed = drafts.pop(key, None) is not None
        if changed:
            self._notify("unread", (key,))      # the Chats list shows the draft

    # --- distance and direction (F-MP-1) ------------------------------------- #
    def _position_of(self, rec):
        """(lat, lon) a contact or node advertised; a contact's own copy first."""
        rec = rec or {}
        pub = rec.get("pubkey")
        for r in (rec, self._contacts.get(pub) or {}, self._nodes.get(pub) or {}):
            if mcbadge_geo.valid(r.get("lat"), r.get("lon")):
                return (r.get("lat"), r.get("lon"))
        return (None, None)

    def distance_text(self, rec):
        """"1.2 km NE" from this badge to a node or contact, or None when either position is
        unknown (set your own under Settings, Position)."""
        lat, lon = self._position_of(rec)
        return mcbadge_geo.describe(self.position(), lat, lon)

    def distance_key(self, rec):
        lat, lon = self._position_of(rec)
        return mcbadge_geo.distance_key(self.position(), lat, lon)

    # --- this node's position ------------------------------------------------ #
    def position(self):
        """(lat, lon) as floats from the settings, or None when not set."""
        try:
            lat = float(self.get_setting("lat") or "")
            lon = float(self.get_setting("lon") or "")
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except ValueError:
            pass
        return None

    # --- export / import ----------------------------------------------------- #
    def export_config(self, path):
        """Write contacts, channels and settings (not the identity's keys) to a JSON file.
        Returns (ok, info)."""
        try:
            import json
            data = {
                "app": MESHCORE_APP, "kind": "meshcore-badge-config", "version": 1,
                "nickname": self.nickname(),
                "identity_pub": self.get_identity()[0].hex() if self.has_identity() else None,
                "contacts": [{"name": c.get("name"), "pubkey": c.get("pubkey"),
                              "type": c.get("type"), "fav": bool(c.get("fav")),
                              "path": c.get("path").hex() if c.get("path") else None,
                              "path_raw": c.get("path_raw") or 0}
                             for c in self._contacts.values()],
                "channels": [{"name": c.name, "psk": c.psk_b64} for c in self._channels
                             if c.name != PUBLIC_CHANNEL.name],
                "channel_opts": self._prefs().get_dict("channel_opts", {}) or {},
                "settings": {name: self.get_setting(name) for name in mcbadge_settings.DEFAULTS},
            }
            mcbadge_store.atomic_write(path, json.dumps(data))
            print("MeshCore: config exported to", path)
            return (True, path)
        except Exception as e:
            print("MeshCore: export error:", repr(e))
            return (False, str(e))

    def import_config(self, path):
        """Read a file written by export_config(): adds what is not there yet, replaces the
        settings. Returns (ok, summary)."""
        try:
            import json
            with open(path, "r") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "contacts" not in data or "channels" not in data:
                return (False, "not a config file of this app")
            added = changed = skipped = 0
            for c in data.get("contacts") or []:
                pub = c.get("pubkey")
                if pub and len(pub) == 64 and pub not in self._contacts:
                    ok, err = self.add_contact(pub, c.get("name"), c.get("type") or ADV_TYPE_CHAT)
                    if ok:
                        self.set_favorite(pub, bool(c.get("fav")))
                        path_hex = c.get("path")
                        if path_hex:
                            try:
                                self._contacts[pub]["path"] = bytes.fromhex(path_hex)
                                self._contacts[pub]["path_raw"] = c.get("path_raw") or len(path_hex) // 2
                            except ValueError:
                                pass
                        self._save_contacts()
                        added += 1
                    else:
                        skipped += 1
            for ch in data.get("channels") or []:
                if ch.get("name") and self.get_channel(ch["name"]) is None:
                    if self.add_channel(ch["name"], ch.get("psk") or "")[0]:
                        added += 1
                    else:
                        skipped += 1
            for name, value in (data.get("channel_opts") or {}).items():
                for key, v in (value or {}).items() if isinstance(value, dict) else ():
                    if not self.set_channel_opt(name, key, v)[0]:
                        skipped += 1
            for name, value in (data.get("settings") or {}).items():
                if name in mcbadge_settings.DEFAULTS and self.set_setting(name, value)[0]:
                    changed += 1
            print("MeshCore: config imported from %s: %d added, %d settings, %d skipped"
                  % (path, added, changed, skipped))
            return (True, "%d added, %d settings" % (added, changed))
        except Exception as e:
            print("MeshCore: import error:", repr(e))
            return (False, str(e))

    def _mount_sd(self):
        """Mount the SD card if it is not mounted; returns the folder it is mounted on."""
        from mpos import SDCardManager
        if not SDCardManager.is_mounted():
            SDCardManager.mount()
        return SDCardManager.get_mount_point() or "/sdcard"

    def _sd_operation(self, fn):
        """Run fn() with the radio stopped, and start the radio again afterwards. The SD card
        sits on the radio's SPI bus: a card transaction in the middle of one of the radio's
        (byte-at-a-time) transactions is how the chip gets wedged, and the other way round a
        block of the card is written with the wrong bytes."""
        was = self._running and not simulation_mode
        if was:
            self.stop()
        try:
            return fn()
        finally:
            if was:
                self.start()

    def export_config_to_sd(self, name="meshcore_config.json"):
        def _do():
            try:
                path = "%s/%s" % (self._mount_sd(), name)
            except Exception as e:
                return (False, "no SD card (%s)" % e)
            return self.export_config(path)
        return self._sd_operation(_do)

    def import_config_from_sd(self, name="meshcore_config.json"):
        def _do():
            try:
                path = "%s/%s" % (self._mount_sd(), name)
            except Exception as e:
                return (False, "no SD card (%s)" % e)
            return self.import_config(path)
        return self._sd_operation(_do)

    def import_identity_from_sd(self, name="meshcore_identity.json"):
        """Take the identity (name + keypair) from a backup file. Everything that knows this
        badge by its key will see a different node afterwards. Returns (ok, info)."""
        return self._sd_operation(lambda: self._read_identity_from_sd(name))

    def _read_identity_from_sd(self, name):
        try:
            import binascii
            import json
            path = "%s/%s" % (self._mount_sd(), name)
            with open(path, "r") as f:
                data = json.load(f)
            pub = binascii.unhexlify(data["public_key"].encode())
            prv = binascii.unhexlify(data["private_key"].encode())
            if len(pub) != 32 or len(prv) != 64:
                return (False, "not an identity backup file")
            with _PrefsEdit() as (_, ed):
                ed.put_string("identity_pub", pub.hex())
                ed.put_string("identity_prv", prv.hex())
                if data.get("name"):
                    ed.put_string("nickname", data["name"])
            self._identity_cache = None
            print("MeshCore: identity imported, node id 0x%02x" % pub[0])
            self._identity_changed()
            self._notify("identity", pub)
            return (True, "node %02x, %s" % (pub[0], data.get("name") or ""))
        except Exception as e:
            print("MeshCore: identity import error:", repr(e))
            return (False, str(e))

    # --- servers: repeaters and room servers (F-RP-1..3, F-RM-*) ------------- #
    def server(self, pubkey_hex):
        """What we know about a server node we deal with, or None."""
        return self._managed.get(pubkey_hex)

    def _server_candidates(self):
        """(pubkey, secret) for every server we derived a shared key with."""
        out = []
        for pub_hex, e in self._managed.items():
            if e.get("secret") is not None:
                other = self._unhex(pub_hex)
                if other:
                    out.append((other, e["secret"]))
        return out

    def _server_entry(self, pubkey_hex):
        e = self._managed.get(pubkey_hex)
        if e is None:
            node = self._nodes.get(pubkey_hex) or self._contacts.get(pubkey_hex) or {}
            e = {"pubkey": pubkey_hex, "id": pubkey_hex[:2],
                 "name": node.get("name"), "type": node.get("type"),
                 "secret": None, "perms": 0, "admin": False, "role": "not logged in",
                 "path": None, "path_raw": 0, "pending": [], "await": None, "last_ts": 0,
                 "stats": None, "owner": None, "raw": None, "last": None}
            self._managed[pubkey_hex] = e
        return e

    def _next_ts(self, entry):
        """A timestamp for a packet to this server: the real time when we know it, and always
        higher than the last one we sent it, also across a reboot. The server silently drops a
        login with a timestamp it has seen before, and before the time is known our clock is
        somewhere in 2000: far below what we sent while it was known."""
        import time
        floor = entry.get("last_ts") or 0
        if not floor:
            try:
                floor = int(self._get_dict("server_ts").get(entry["pubkey"]) or 0)
            except Exception:
                floor = 0
        ts = max(self.now_s() or mcbadge_clock.wall_s(), floor + 1)
        entry["last_ts"] = ts
        self._put_dict_item("server_ts", entry["pubkey"], ts)
        return ts

    def _send_server_packet(self, e, payload_type, payload):
        """To a server: along the route it taught us if any, else flooded."""
        path = e.get("path")
        if path:
            route, path_raw = ROUTE_TYPE_DIRECT, (e.get("path_raw") or len(path))
        else:
            route, path_raw, path = ROUTE_TYPE_FLOOD, self._flood_len(), b""
        pkt = MeshCorePacket(make_header(route, payload_type), path_raw, path, payload)
        try:
            self._remember(pkt.packet_hash())   # de-dupe a repeater's echo
        except Exception:
            pass
        self._enqueue_tx(pkt.to_bytes())

    def server_login(self, pubkey_hex, password):
        """Log in to a repeater or room server with a password (ANON_REQ). Returns (ok, err).

        Deriving the shared key takes about 0.6 s on the badge: call it off the UI thread.
        A server that refuses the password answers nothing at all: the state stays
        "not logged in" (see `server`, key "await")."""
        pub, prv = self.get_identity()
        other = self._unhex(pubkey_hex)
        if pub is None:
            return (False, "no identity")
        if not other or len(other) != 32:
            return (False, "not a valid public key")
        problem = self._tx_ready()
        if problem:
            return (False, problem)
        try:
            secret = mcbadge_crypto.shared_secret(prv, other)
        except Exception as e:
            return (False, str(e))
        e = self._server_entry(pubkey_hex)
        e["secret"] = secret
        ts = self._next_ts(e)
        e["await"] = ("login", ts)
        # a room server is told to send the messages since our last visit
        sync = e.get("sync_ts") if e.get("type") == ADV_TYPE_ROOM else None
        try:
            payload = mcbadge_req.encode_login(secret, pub, other[0], ts, password, sync)
        except ValueError as err:
            e.pop("await", None)
            return (False, str(err))
        self._send_server_packet(e, PAYLOAD_TYPE_ANON_REQ, payload)
        print("MeshCore: login sent to %s" % (e.get("name") or pubkey_hex[:2]))
        self._notify("server", (pubkey_hex, "login-sent"))
        return (True, None)

    def server_request(self, pubkey_hex, req_type, data=b""):
        """Ask something of a server we are logged in to. Returns (ok, err)."""
        e = self._managed.get(pubkey_hex)
        pub, _ = self.get_identity()
        if e is None or e.get("secret") is None or pub is None:
            return (False, "log in first")
        problem = self._tx_ready()
        if problem:
            return (False, problem)
        ts = self._next_ts(e)
        e["pending"] = (e.get("pending") or [])[-7:] + [(ts, req_type)]
        payload = mcbadge_req.encode_req(e["secret"], pub, e["id"] and int(e["id"], 16),
                                           ts, req_type, data)
        self._send_server_packet(e, PAYLOAD_TYPE_REQ, payload)
        return (True, None)

    def server_cli(self, pubkey_hex, command):
        """Send one CLI command to a server we are admin of. Only commands mcbadge_rptcfg
        builds go out (its check_command is the gate, here and again in the encoder).
        Each goes out with an "NN|" tag that the firmware echoes, so its reply is matched
        to it even when an earlier answer got lost. Returns (ok, err)."""
        e = self._managed.get(pubkey_hex)
        pub, _ = self.get_identity()
        if e is None or e.get("secret") is None or pub is None:
            return (False, "log in first")
        if not e.get("admin"):
            return (False, "commands need the admin password")
        why = mcbadge_rptcfg.check_command(command, bytes(pub).hex())
        if why:
            return (False, "refused: %s" % why)
        problem = self._tx_ready()
        if problem:
            return (False, problem)
        ts = self._next_ts(e)
        tag = (e.get("cli_tag") or 0) % 99 + 1
        e["cli_tag"] = tag
        sent = e.setdefault("cli_sent", {})
        sent[tag] = command
        for old in [t for t in sent if t != tag and (tag - t) % 99 > 20]:
            del sent[old]                # tags are reused after 99 commands
        payload = mcbadge_req.encode_cli(e["secret"], pub, int(pubkey_hex[:2], 16), ts, command,
                                         tag=tag, own_pubkey_hex=bytes(pub).hex())
        # an untagged reply (firmware without the prefix) belongs to the latest command
        e["cli_pending"] = command
        self._send_server_packet(e, PAYLOAD_TYPE_TXT_MSG, payload)
        print("MeshCore: command %02d '%s' sent to %s" % (
            tag, command if not command.startswith("password ") else "password ***",
            e.get("name") or pubkey_hex[:2]))
        return (True, None)

    def cli_value(self, pubkey_hex, command):
        """The last reply to `command` from that server: (text, unix time) or None."""
        e = self._managed.get(pubkey_hex) or {}
        return (e.get("cli_values") or {}).get(command)

    def _note_cli_reply(self, pub_hex, e, cmd, text):
        """Keep the answer per command, and what a successful change means for the cache."""
        now = mcbadge_clock.wall_s()
        values = e.setdefault("cli_values", {})
        if not cmd.startswith("password "):        # never keep a password as a cache key
            values[cmd] = (text, now)
        ok = text.startswith("OK") or text.startswith("(OK") or text.startswith("password now: ")
        if not ok:
            return
        if cmd.startswith("set ") and not cmd.startswith("set radio "):
            key, _sp, val = cmd[4:].partition(" ")
            values["get " + key] = (val, now)
        elif cmd.startswith("password "):
            new = cmd[9:]
            if text[len("password now: "):].strip() == new:
                # the server now wants the new password: keep logging in with it
                self.remember_server_password(pub_hex, new)
        elif cmd.startswith("powersaving "):
            values["powersaving"] = (cmd[12:], now)

    def _handle_server_text(self, pkt):
        """A TXT_MSG from a server we logged in to, of the CLI type: the answer to a command.
        Tried before the DMs: a repeater can be a contact too, and its answer then decoded as
        a chat message from it. Other text types are left to the DM code."""
        self_hash = self.node_id()
        if self_hash is None or len(pkt.payload) < 2:
            return False
        got = mcbadge_req.decode_envelope(pkt.payload, self_hash, self._server_candidates())
        if not got:
            return False
        pub_hex = got[0].hex()
        d = mcbadge_req.parse_cli_reply(got[1])
        e = self._managed.get(pub_hex)
        if d is None or e is None or d[1] != mcbadge_req.TXT_TYPE_CLI_DATA:
            return False
        tag, text = mcbadge_rptcfg.split_reply(d[2])
        sent = e.get("cli_sent") or {}
        if tag is not None and tag in sent:
            cmd = sent.pop(tag)
            if cmd == e.get("cli_pending"):
                e["cli_pending"] = None
        elif tag is None:
            cmd = e.get("cli_pending") or "?"
            e["cli_pending"] = None
        else:
            cmd = "?"
        raw = d[2][3:] if tag is not None else d[2]
        secret_cmd = cmd.startswith("password ")
        e["cli"] = {"command": "password ***" if secret_cmd else cmd,
                    "reply": "password changed" if secret_cmd and text.startswith("password now: ") else raw}
        e["last"] = "cli"
        if cmd != "?":
            self._note_cli_reply(pub_hex, e, cmd, text)
        print("MeshCore: %s answered '%s': %s" % (e.get("name") or pub_hex[:2],
                                                  e["cli"]["command"], e["cli"]["reply"]))
        self._notify("server", (pub_hex, "cli"))
        return True

    def _handle_response(self, pkt):
        """A RESPONSE packet addressed to us, from a server we logged in to."""
        self_hash = self.node_id()
        if self_hash is None or len(pkt.payload) < 2:
            return False
        got = mcbadge_req.decode_envelope(pkt.payload, self_hash, self._server_candidates())
        if not got:
            return False
        return self._dispatch_response(got[0].hex(), got[1])

    def _answer_in_path(self, dec):
        pub_hex = dec["pubkey"].hex()
        e = self._managed.get(pub_hex)
        if e is None:
            return
        path = dec.get("path") or b""
        if path and not e.get("path"):
            # the route our flooded request took: the next one can go along it directly
            e["path"] = path
            e["path_raw"] = dec.get("path_len_raw", len(path))
            hops = e["path_raw"] & 63
            print("MeshCore: learned route to %s (%d hop%s)" % (
                e.get("name") or pub_hex[:2], hops, "" if hops == 1 else "s"))
        self._dispatch_response(pub_hex, dec["extra"])

    def _dispatch_response(self, pub_hex, pt):
        """A server answered. Which question, is told by the timestamp it echoes (or, right
        after a login, by there being a login to answer)."""
        import struct
        e = self._managed.get(pub_hex)
        if e is None or len(pt) < 5:
            return False
        if e.get("await"):
            what = e["await"][0]
            e["await"] = None
            if what == "login":
                d = mcbadge_req.parse_login_reply(pt)
                if d is None:
                    return False
                e["admin"] = d["is_admin"]
                e["perms"] = d["permissions"]
                e["fw_level"] = d["firmware_level"]
                e["role"] = mcbadge_req.permissions_text(d["permissions"], d["is_admin"])
                e["last"] = "login"
                print("MeshCore: logged in to %s as %s" % (e.get("name") or pub_hex[:2], e["role"]))
                self._notify("server", (pub_hex, "login"))
                return True
        ts = struct.unpack_from("<I", pt, 0)[0]
        kind = None
        for i, (t, req) in enumerate(e.get("pending") or []):
            if t == ts:
                kind = req
                e["pending"] = e["pending"][:i] + e["pending"][i + 1:]
                break
        if kind == mcbadge_req.REQ_GET_STATUS:
            e["stats"] = mcbadge_req.parse_stats(pt)
            e["last"] = "stats"
        elif kind == mcbadge_req.REQ_GET_OWNER:
            e["owner"] = mcbadge_req.parse_owner(pt)
            e["last"] = "owner"
            if e["owner"] and e["owner"].get("name") and not e.get("name"):
                e["name"] = e["owner"]["name"]      # not heard since boot: now we know its name
        elif kind == mcbadge_req.REQ_GET_TELEMETRY:
            e["telemetry"] = mcbadge_req.parse_telemetry(pt)
            e["last"] = "telemetry"
        elif kind == mcbadge_req.REQ_GET_NEIGHBOURS:
            e["neighbours"] = mcbadge_req.parse_neighbours(pt)
            e["last"] = "neighbours" if e["neighbours"] else "raw"
            if e["last"] == "raw":
                e["raw"] = {"ts": ts, "req": kind, "data": pt[4:]}
        else:
            e["raw"] = {"ts": ts, "req": kind, "data": pt[4:]}
            e["last"] = "raw"
        print("MeshCore: %s answered %s" % (e.get("name") or pub_hex[:2], e["last"]))
        self._notify("server", (pub_hex, e["last"]))
        return True

    # --- remembering a server password, sealed ------------------------------ #
    def _seal_key(self):
        """A key for sealed settings, derived from this node's private key: the sealed text is
        of no use anywhere but on the badge that sealed it."""
        import hashlib
        _, prv = self.get_identity()
        if prv is None:
            return None
        return hashlib.sha256(b"meshcore-badge sealed v1" + bytes(prv)).digest()

    def seal(self, text):
        key = self._seal_key()
        if key is None:
            return None
        import binascii
        try:
            return binascii.b2a_base64(mcbadge_dm.encrypt_then_mac(key, text.encode("utf-8"))).decode().strip()
        except Exception as e:
            print("MeshCore: seal error:", repr(e))
            return None

    def unseal(self, blob):
        key = self._seal_key()
        if not blob or key is None:
            return None
        import binascii
        try:
            data = binascii.a2b_base64(blob.encode() if isinstance(blob, str) else blob)
            pt = mcbadge_dm.mac_then_decrypt(key, data[:mcbadge_dm.CIPHER_MAC_SIZE],
                                             data[mcbadge_dm.CIPHER_MAC_SIZE:])
        except Exception:
            return None
        if pt is None:
            return None
        nul = pt.find(b"\x00")
        return (pt if nul < 0 else pt[:nul]).decode("utf-8", "replace")

    def remember_server_password(self, pubkey_hex, password):
        """Keep a server's password, sealed (F-RP-1). Returns (ok, err)."""
        blob = self.seal(password or "")
        if blob is None:
            return (False, "no identity to seal it with")
        return self._put_dict_item("server_pw", pubkey_hex, blob)

    def server_password(self, pubkey_hex):
        return self.unseal((self._get_dict("server_pw") or {}).get(pubkey_hex))

    def _get_dict(self, key):
        try:
            return self._prefs().get_dict(key, {}) or {}
        except Exception:
            return {}

    def _put_dict_item(self, key, item, value):
        try:
            with _PrefsEdit() as (p, ed):
                d = dict(p.get_dict(key, {}) or {})
                d[item] = value
                ed.put_dict(key, d)
            return (True, None)
        except Exception as e:
            return (False, str(e))

    # --- accessors (UI) ----------------------------------------------------- #
    def get_nodes(self):
        # most-recently-heard first
        return sorted(self._nodes.values(), key=lambda n: n.get("seq", 0), reverse=True)

    def get_node(self, pubkey_hex):
        return self._nodes.get(pubkey_hex)

    @staticmethod
    def _note_route(msg, pkt):
        """Keep the repeaters a flooded message came through (F-DM-5): hex, with the size of
        one hash, so the details can name them."""
        try:
            path = bytes(pkt.path or b"")
            if path:
                msg["route"] = path.hex()
                msg["route_hs"] = pkt.path_hash_size()
        except Exception:
            pass

    def route_names(self, msg):
        """The repeaters of a message's route, first to last: a name where one is known, else
        the hash in hex. [] without a route."""
        route = (msg or {}).get("route")
        if not route:
            return []
        step = 2 * ((msg.get("route_hs") or 1))
        out = []
        for i in range(0, len(route) - step + 1, step):
            h = route[i:i + step]
            out.append(self.name_by_prefix(h, include_self=False) or h)
        return out

    MAX_SERVER_NAMES = 64

    def _server_names(self):
        """Names of repeaters and room servers heard in adverts, kept across reboots: they
        advertise only every few hours, and a route is unreadable without them."""
        if getattr(self, "_server_names_cache", None) is None:
            self._server_names_cache = self._get_dict("server_names")
        return self._server_names_cache

    def _keep_server_name(self, pubkey_hex, name):
        names = self._server_names()
        if names.get(pubkey_hex) == name:
            return                                  # nothing new: no flash write
        names.pop(pubkey_hex, None)
        names[pubkey_hex] = name
        while len(names) > self.MAX_SERVER_NAMES:
            names.pop(next(iter(names)))
        # written by the worker at most once a minute (_flush_server_names): adverts are
        # untrusted, and each new name would otherwise rewrite the preferences file
        self._server_names_dirty = True

    def _flush_server_names(self, force=False):
        if not getattr(self, "_server_names_dirty", False):
            return
        if not force and (self._ms_since(getattr(self, "_server_names_ms", None)) or 10 ** 9) < 60000:
            return
        self._server_names_dirty = False
        self._server_names_ms = self._now_ms()
        try:
            with _PrefsEdit() as (_, ed):
                ed.put_dict("server_names", dict(self._server_names()))
        except Exception as e:
            print("MeshCore: server names not saved:", repr(e))

    def name_by_prefix(self, prefix_hex, include_self=True):
        """The name of a node whose public key starts with prefix_hex: a contact, a node
        heard this session, or this badge. None when unknown or not unique."""
        prefix_hex = (prefix_hex or "").lower()
        if not prefix_hex:
            return None
        pub, _ = self.get_identity() if include_self else (None, None)
        if pub is not None and bytes(pub).hex().startswith(prefix_hex):
            return self.nickname() or "this badge"
        names = {}
        for table in (self._nodes, self._contacts):
            for k, v in table.items():
                if k.startswith(prefix_hex) and v.get("name"):
                    names[k] = v["name"]
        for k, v in self._server_names().items():
            if k.startswith(prefix_hex) and k not in names:
                names[k] = v
        return list(names.values())[0] if len(names) == 1 else None

    def get_channels(self):
        return list(self._channels)

    def get_channel_names(self):
        names = [c.name for c in self._channels]
        if self.get_setting("channel_sort") == "name":
            names.sort(key=lambda n: n.lstrip("#").lower())
        return names

    def get_channel(self, name):
        for c in self._channels:
            if c.name == name:
                return c
        return None

    def get_messages(self, channel_name):
        return list(self._messages.get(channel_name, []))

    def get_packets(self):
        return list(self._packets)

    def clear(self):
        self._packets = []
        self._count = 0

    # --- subscribers -------------------------------------------------------- #
    def add_subscriber(self, cb):
        if cb not in self._subscribers:
            self._subscribers.append(cb)

    def remove_subscriber(self, cb):
        try:
            self._subscribers.remove(cb)
        except ValueError:
            pass

    def _notify(self, event, data):
        for cb in list(self._subscribers):
            try:
                cb(event, data)
            except Exception as e:
                print("MeshCoreManager: subscriber error:", repr(e))

    # --- simulation (desktop) ---------------------------------------------- #
    def _start_simulation(self):
        if self._sim_started:
            return
        self._sim_started = True
        try:
            import _thread
            _thread.start_new_thread(self._sim_loop, ())
        except Exception:
            self._sim_feed()

    def _sim_loop(self):
        import time
        time.sleep(1)
        self._sim_feed()

    def _sim_feed(self):
        import struct
        # a chat node advert + a repeater advert + a public message
        def advert(pk0, flags, name):
            pk = bytes([pk0]) + bytes(range(31))
            return pk + struct.pack("<I", 0x662d5a10) + b"\x00" * 64 + bytes([flags]) + name
        from mcbadge_advert import ADV_TYPE_CHAT, ADV_TYPE_REPEATER, ADV_NAME_MASK
        self._ingest(MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_ADVERT),
                                    encode_path_len(0), b"",
                                    advert(0xa1, ADV_TYPE_CHAT | ADV_NAME_MASK, b"SimChat")).to_bytes(),
                     rssi=-80, snr=8.0)
        self._ingest(MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_ADVERT),
                                    encode_path_len(0), b"",
                                    advert(0xb2, ADV_TYPE_REPEATER | ADV_NAME_MASK, b"RoofRepeater")).to_bytes(),
                     rssi=-95, snr=5.5)
        grp = encode_group_text(PUBLIC_CHANNEL, "SimChat", "hello from sim", 0x662d5a10)
        self._ingest(MeshCorePacket(make_header(ROUTE_TYPE_FLOOD, PAYLOAD_TYPE_GRP_TXT),
                                    encode_path_len(0), b"", grp).to_bytes(),
                     rssi=-80, snr=8.0)
