# MeshCore+ for MicroPythonOS

**This repository is a fork** of [lucid-void/fri3d-meshcore](https://github.com/lucid-void/fri3d-meshcore)
(v0.6.0, MIT), continued as its own app with the ID **`be.steeman.meshcore`**. It installs next to
`org.fri3d.meshcore`, not over it, so both have their own identity, contacts and settings. What
changed compared with upstream is the commit history on top of `23af1a9`; general fixes are sent
back upstream as pull requests. Maintained by David Steeman.

A [MeshCore](https://meshcore.io/) LoRa mesh client for the Fri3d Camp 2026 badge
(ESP32-S3 + Seeed Wio-SX1262), packaged as a [MicroPythonOS](https://micropythonos.com) app with
the app ID **`be.steeman.meshcore`**, published on [BadgeHub](https://badgehub.eu) as
**MeshCore+**. A tag `vX.Y.Z` publishes a new version (the release workflow; it needs the
repository secret `BADGEHUB_API_TOKEN`).

**Installing from the AppStore fails on MicroPythonOS 0.23.1**, for this app and for others:
BadgeHub ignores `Range` requests, so the download cannot resume when the connection drops, and
a failed download leaves the app folder gone. Until that is fixed, install from source (below).

- **Chats** — every channel and contact in one list, newest message first, with unread counters.
- **Quick messages** — one press puts a phrase in your message ("OK", "On my way", ...); the list
  is yours to edit. With your position set, "My position" puts it in, with a map link.
- **Discovered nodes & contacts** — nodes heard via adverts, of every type (chat, repeater, room
  server, sensor), with hops and last-heard. Add a chat node as a contact to chat; favorites sort
  first. A contact's details (MENU, or a long press on it) show its key, route and signal; set its
  route by hand ("72b5,8454", nearest repeater first) and ping it: a TRACE out to its last
  repeater and back, with the SNR of every hop.
- **Distance and direction** — with your own position set, contacts and discovered nodes that
  advertise a position show how far away they are and which way ("1.2 km NE"); Discovered can be
  sorted by distance.
- **Repeats of your channel messages** — "✓ 3x" when your message was heard back by three routes;
  the details name the repeaters that first passed it on.
- **Drafts** — leave a chat halfway through a message and it is still there when you come back;
  the Chats list shows "Draft: ...". Kept until the badge restarts.
- **Repeaters nearby** — Discovered menu (MENU, or a long press on a node), Find repeaters nearby:
  the repeaters in direct radio range answer, with how well each heard you and you it.
- **Packet log** — Me tab, Packet log: the last 100 packets heard (route, type, path, size,
  signal), marked "decoded" when the app understood them.
- **Search** — MENU on the Chats tab (or a long press on a chat), Search: every message that
  contains all the words, in every chat, newest first; a tap opens the chat.
- **Public `#` channels** — send/receive group messages, interoperable with the MeshCore apps.
- **Private channels** — a new key generated on the badge, a key in hex or base64, or a
  `meshcore://channel/add` link; share a channel as a QR code.
- **Encrypted direct messages** — 1:1 messages (X25519 + AES-128 + HMAC) with delivery acks. The
  first one is flooded; once the contact returns the route, the next ones take it, and only when
  the last attempt on that route fails does it go back to flooding.
- **Message details** — A or a tap on a message: time, signal, hops, and for one of your own DMs
  "Send again" or "Stop waiting". A line per day, and between read and unread messages.
- **Channels your way** — rename a private channel, mute it, keep its messages for N days, sort
  by name; block a sender.
- **Path hash size** — Messaging settings: 1, 2 or 3 bytes per repeater in the path of what you send
  (at most 64, 32 or 21 hops). 2-byte by default since 0.9.9; repeaters with firmware older than
  1.14 drop 2-byte and 3-byte messages, so choose 1-byte where those are still around.
- **Flood scope** — send floods inside a region (transport codes), as current MeshCore apps do;
  region `be` by default (clear it in Messaging for unscoped floods); a channel can have its
  own (channel menu, Flood scope). Message details show the repeaters a message came through,
  by name where known.
- **Answer test messages** — off by default (Messaging settings). A message with the word "test" gets
  an answer in the `#test` channel (not in #public or any other channel; every badge joins `#test` once, since 0.9.11) or as a DM: `@[Bob] ack Dendermonde 2 hops 2f,5b,33`
  (`0 hops direct` without repeaters; the text before the hop count is yours to set, "ack" when empty). Badges with the same answer text are a team: on a
  channel each waits its own slot, and one that hears a team mate answer first stays quiet.
- **Quiet hours** — no buzzer between two hours of the day. Times on screen and quiet hours follow
  the time zone chosen in the MicroPythonOS settings (Settings, Timezone).
- **Automatic contacts** — a chat node heard within N hops becomes a contact by itself.
- **Position, backup** — a position in your advert; settings (never your keys) to and from the
  SD card (FAT32; the card must not be exFAT).
- **Repeaters and room servers** — log in with a password (kept sealed on the badge), read a
  repeater's status, telemetry (battery, temperature, GPS, other sensors), its neighbours and its
  owner information, and trace it (the SNR both ways). A blank password logs in a badge that is on
  the server's access list. As admin, **Settings** changes a repeater over the air: name,
  position, owner, guest and admin password, transmit power and the other radio timings, routing
  (repeat, flood limits, loop detection), advert intervals, the radio itself (try it for 10
  minutes, or save it for after a reboot), regions, permissions of a contact, and actions
  (advert, clock sync, discover neighbours, clear stats, power saving, reboot). Every command is
  built from a known setting and a checked value, never typed text, because the firmware matches
  commands by their first letters; power off, firmware update, a new private key and erase are
  never sent.
- **Radio presets** — the presets published by the MeshCore project (EU/UK (Narrow) by default),
  or your own frequency, bandwidth, spreading factor, coding rate and power. Changed live.
- **Identity** — Ed25519 keypair (pure-Python, on-device), signed adverts (manual, or automatic
  every 3 hours at most), contact QR to share.
- **Background radio service** — an on/off toggle in the Me tab runs the node in the background
  (receive when the app is closed) and self-heals the radio; off = radio idle.
- **Notifications** — a system notification, the buzzer sound that goes with it, and the badge's
  LEDs in a colour per message kind (green DM, blue channel).

Wire-compatible with real MeshCore nodes. Protocol logic is pure-Python and unit-tested off-badge.

**On the radio:** the display and the LoRa chip share one SPI bus on this badge. The app pauses
screen refreshes around every radio transaction and its watchdog recovers a chip that went
silent anyway ([MicroPythonOS#426](https://github.com/MicroPythonOS/MicroPythonOS/issues/426)).

**On the clock:** a badge without WiFi does not know the time. The app derives it from adverts of
nodes that do (two different nodes within 2 minutes of each other); until then the chat shows no
times and retention does not count. On MicroPythonOS 0.23.1 the OS's WiFi boot service often fails
with "can't create thread"; the app then starts the OS's WiFi auto-connect itself 30 s after the
start (once a minute, at most 5 times; not while the phone link is on), and a connect syncs the
time over NTP.

## Why the modules are called `mcbadge_*`

MicroPythonOS resolves an app's modules by their bare name, across all installed apps. The
upstream app (`org.fri3d.meshcore`) and this one used to have modules with the same names
(`meshcore_manager`, ...), so whichever app's service imported first decided which code both
apps got: on one boot this app's boot service was handed the upstream manager, read *its*
preferences, and concluded that the radio service was off. Every module of this app therefore
has a name of its own.

## Controls

The app is made for the joystick and the buttons first, and every control is also a real button,
so a tap on the touch screen does the same.

| Input | What it does |
|---|---|
| Joystick | move the focus ring |
| A | choose: open the focused conversation, press the focused button |
| X | back (the system's back button). In a chat it closes the keyboard first |
| B, Y | focus to the next / the previous control (the system's behaviour) |
| MENU | in the lists: a menu for the focused row (mark read, favorite, remove, share). In a chat: show or hide the keyboard |
| Touch | tap, and drag a list to scroll it |

Messages are at most 150 characters (and 160 bytes); the chat shows `used/150`.

## Requirements

**Badge coprocessor (CH32) firmware 2.0.2 or newer**, which in practice means
**MicroPythonOS 0.17.0 or newer** — the first release that ships a fixed coprocessor (2.0.3).

The SX1262's reset line is wired only to the CH32 coprocessor, not to the ESP32-S3, so the only
way to hardware-reset a wedged radio is to write the CH32's config register twice — assert reset,
then release it. Two consecutive I2C register writes is exactly the pattern that crashes CH32
firmware 2.0.1: the badge black-screens, all further I2C returns `ENODEV`, and only a power-cycle
recovers it ([MicroPythonOS#224](https://github.com/MicroPythonOS/MicroPythonOS/issues/224)). Since
this app resets the radio on its recovery path, a badge that keeps losing the radio could
black-screen itself. Fixed in badge firmware
[v2.0.2](https://github.com/Fri3dCamp/badge_2026_fw/releases/tag/v2.0.2). MicroPythonOS installs
whichever coprocessor firmware it carries automatically at boot: 0.16.1 carries the broken 2.0.1,
and 0.17.0 is the first release carrying a fixed one (2.0.3).

**If OSUpdate says your badge is up to date on 0.16.1**, it is checking a stale mirror rather than
telling you the truth. OSUpdate on 0.16.1 only ever queries `updates.micropythonos.com`, whose
manifest still advertises 0.16.1; the alternate `updates.micropythonos.org` mirror is the one
serving 0.17.0, and it is only consulted by 0.17.0 and later — which you cannot reach from 0.16.1.
Until that is fixed upstream, update by flashing
`https://updates.micropythonos.org/releases/esp32s3/MicroPythonOS_esp32s3_0.17.0.ota`, or install a
[release build](https://github.com/MicroPythonOS/MicroPythonOS/releases) over USB.

MeshCore checks `mpos.io_expander.version` at launch and shows a notice you have to acknowledge if
the coprocessor is older — there is no manifest field for a minimum firmware version yet
([MicroPythonOS#223](https://github.com/MicroPythonOS/MicroPythonOS/issues/223)), so the check has
to happen at runtime. The app still runs on older firmware: the reset path is widely spaced,
pauses LVGL's I2C traffic, and backs off exponentially when recovery keeps failing, which makes a
crash unlikely — but the defect is in firmware and cannot be fixed from the app.

**Upgrading with the radio service already on:** app updates keep your settings (only uninstalling
clears them), so the first time this version runs on a badge with old coprocessor firmware it turns
the background radio service **off** once, and says so. That happens at boot as well as on launch,
since the boot service starts the radio headless with no UI to warn through. It is a one-time
migration: turn the service back on from the Me tab and it stays on, on the assumption you have
read the warning. Updating the OS is the real fix.

Your coprocessor version is shown on the **Me** tab, and from the REPL:
```python
import mpos; print(mpos.io_expander.version)   # want (2, 0, 2) or newer
```

## Layout

```
be.steeman.meshcore/          # the app payload — exactly what ships in the .mpk
  MANIFEST.JSON              # app manifest (launcher activity + boot_completed service)
  icon_64x64.png            # the app icon (also what BadgeHub shows)
  mcbadge.py                # UI (activities)
  mcbadge_chat.py           # one conversation: channels and DMs
  mcbadge_ui.py             # shared UI building blocks (rows, dialogs)
  mcbadge_manager.py        # radio owner + background service (singleton)
  mcbadge_scope.py          # flood scope: region keys and transport codes
  mcbadge_autoreply.py      # answers to test messages: matching, reply text, team slots
  mcbadge_trace.py          # routes typed by hand, TRACE (ping a route, SNR per hop)
  mcbadge_geo.py            # distance and direction between positions
  mcbadge_req.py            # requests to repeaters and room servers (login, status, telemetry, neighbours)
  mcbadge_packet.py         # packet parse/serialize
  mcbadge_channel.py        # group-channel codec (AES-128 + HMAC)
  mcbadge_crypto.py         # Ed25519 / X25519 (pure-Python)
  mcbadge_advert.py         # advert parse/build + share URIs
  mcbadge_dm.py             # direct-message + ack codec
  mcbadge_clock.py          # the real time, learned from adverts
  mcbadge_settings.py       # the user settings: defaults and validation
  mcbadge_presets.py        # MeshCore radio presets, time on air
  mcbadge_store.py          # chat histories as JSON files, written atomically
  mcbadge_version.py        # minimum badge firmware + version comparison
  mcbadge_boot_service.py   # boot_completed service (starts the radio if enabled)
  fonts/                    # Archivo Narrow (OFL), the chat font — see below
tests/                      # off-badge unit tests (desktop CPython)
build_mpk.py                # build the .mpk locally (no external deps)
.github/workflows/release.yml   # tag vX.Y.Z -> build + publish (via the marketplace actions)
```

## Install

**On the badge:** once this fork is on BadgeHub, open the **AppStore** app and install
**MeshCore+**. Until then, install from source (below). After launching, enable
**Me → Radio service** (off by default). Only one LoRa app can use the SX1262 at a time — turn
this off before opening the LoRa Chat app, or the upstream MeshCore app if that is installed too.

**From source (development):** copy the app to the badge and verify every file's SHA-256
(`tools/deploy.py` refuses `ttyACMx`/`ttyUSBx` paths, because those numbers change between sessions):
```
ls /dev/serial/by-id/
python3 tools/deploy.py --reboot /dev/serial/by-id/<id>
```
`--reboot` syncs the file system, resets the badge, waits for it and verifies the files again;
without it, restart the app to run the new code. Equivalently, and unverified:
```
mpremote connect /dev/serial/by-id/<id> fs cp -r be.steeman.meshcore :/apps/
```

## Develop

Run the off-badge tests (pure CPython, the app dir goes on `PYTHONPATH`):
```
for t in tests/test_*.py; do PYTHONPATH=be.steeman.meshcore python3 "$t"; done
python3 tools/check_app.py be.steeman.meshcore --slug be.steeman.meshcore
```

Both run in CI on every push (`.github/workflows/ci.yml`), and the release is gated on them.
`check_app.py` covers what the tests cannot: `mcbadge.py`, `mcbadge_manager.py` and
`mcbadge_boot_service.py` import `lvgl`/`mpos`, so nothing off-badge can import them -- it
compiles them, and checks the manifest's entrypoints/classnames, the icon, and that the
fullname matches the folder (and the BadgeHub slug). It also fails on a name that is used but
never defined, on string methods this MicroPython lacks (`str.isalnum`, ...), and on
`group.focus_obj()` (the LVGL binding only has `lv.group_focus_obj()`): three ways to ship a bug
that only shows on the badge.

Build the package locally:
```
python3 build_mpk.py          # -> be.steeman.meshcore_<version>.mpk
```

## Release

Releases are automated and **the git tag is the version** -- no files to edit. Pushing a
`vX.Y.Z` tag runs `.github/workflows/release.yml`, which stamps `X.Y.Z` into `MANIFEST.JSON`,
builds the `.mpk` with [`tjorim/mpos-package-mpk`](https://github.com/tjorim/mpos-package-mpk)
and publishes it with
[`tjorim/mpos-badgehub-publish`](https://github.com/tjorim/mpos-badgehub-publish).

```
git tag v0.4.5
git push origin v0.4.5
```

Use a **new** version each time (BadgeHub can't republish an existing one).

`MANIFEST.JSON` is the **single source** for `name`, `short_description`, `long_description`,
`publisher` and `version` -- the publish action reads them from there. Only BadgeHub-specific
fields (categories, badges, license, git URL, icon) are workflow inputs.

Two things that are easy to get wrong and fail silently:

- **The BadgeHub slug must equal the app fullname** (`be.steeman.meshcore`). The AppStore takes
  the app's fullname *from the slug*, installs into `apps/<slug>`, and its unzipper rejects a
  `.mpk` whose single top-level folder is anything else.
- **The `.mpk` must be uploaded.** BadgeHub does not bundle one for you: the AppStore scans the
  project's files for one with a `.mpk`/`.zip` extension and downloads *that*. Publishing only
  the loose sources gives users "Download failed".

The `BADGEHUB_API_TOKEN` repo secret must be a token for **this** project; mint one with
`POST https://badgehub.eu/api/v3/projects/be.steeman.meshcore/token` while logged in to
badgehub.eu.

Build the package locally (for sideloading):
```
python3 build_mpk.py          # -> be.steeman.meshcore_<version>.mpk
```

## License & credits

MIT — © 2025 lucid-void, © 2026 David Steeman (fork). See [LICENSE](LICENSE).

Adapts / interoperates with these MIT-licensed works (full notices in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)):

- **[fri3d-meshcore](https://github.com/lucid-void/fri3d-meshcore)** © lucid-void — the app this fork started from.

- **[python-pure25519](https://github.com/warner/python-pure25519)** © Brian Warner — Ed25519 math.
- **[meshcore-pi](https://github.com/brianwiddas/meshcore-pi)** © Brian Widdas — X25519 + identity crypto, reference impl.
- **[MeshCore](https://github.com/ripplebiz/MeshCore)** © Scott Powell — protocol / wire-format
  reference, and the wordmark the app icon is derived from (see FAQ 7.4).

The chat font is **[Archivo Narrow](https://github.com/Omnibus-Type/ArchivoNarrow)** © The
Archivo Narrow Project Authors, used under the **SIL Open Font License 1.1** — not MIT (the
licence ships with the font at `be.steeman.meshcore/fonts/OFL.txt`, as the OFL requires). It is
the upstream Regular, subset to Latin-1 so it costs 17 KB of badge flash instead of 91 KB, and
it fits ~57 characters on a chat line where LVGL's built-in Montserrat fits 42.

MESHCORE is a trademark of its owner. This is an independent, community-built client; it is not
affiliated with or endorsed by the MeshCore project.

The AES-128 fallback and all protocol codecs are original pure-Python implementations.
