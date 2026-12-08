"""MeshCore radio presets, the LoRa time-on-air formula, and what this app's radio accepts.

Pure Python, unit-testable on the desktop. The preset list is a copy of what the MeshCore
project publishes at https://api.meshcore.nz/api/v1/config (docs/radio_presets.md), fetched on
2026-12-05. The badge has no reliable network path while the radio runs, so the list is
compiled in instead of downloaded; "custom" covers anything that is not in it.

`cr` is the denominator of the coding rate, as everywhere in this app and in MicroPythonOS's
LoRa driver: 5 = 4/5 ... 8 = 4/8.
"""

import math

# title, frequency (MHz), spreading factor, bandwidth (kHz), coding rate, path hash size
# (0 = the network default of 1 byte; only kept so the list matches the source)
PRESETS = [
    ("Australia", 915.800, 10, 250.0, 5, 2),
    ("Australia (Narrow)", 916.575, 7, 62.5, 7, 2),
    ("Australia (Mid)", 915.075, 9, 125.0, 5, 2),
    ("Australia: SA, WA", 923.125, 8, 62.5, 8, 2),
    ("Australia: QLD", 923.125, 8, 62.5, 5, 2),
    ("Brazil", 923.125, 8, 62.5, 8, 0),
    ("Canada", 910.525, 7, 62.5, 5, 3),
    ("Costa Rica", 910.525, 11, 125.0, 5, 0),
    ("EU/UK (Narrow)", 869.618, 8, 62.5, 8, 0),
    ("EU/UK (Deprecated)", 869.525, 11, 250.0, 5, 0),
    ("Czech Republic (Narrow)", 869.432, 7, 62.5, 5, 2),
    ("EU 433MHz (Long Range)", 433.650, 11, 250.0, 5, 0),
    ("EU 433MHz (Narrow)", 433.650, 8, 62.5, 8, 0),
    ("Hungary", 869.618, 7, 62.5, 5, 2),
    ("Netherlands", 869.618, 7, 62.5, 5, 0),
    ("Netherlands (Limburg)", 869.618, 8, 62.5, 8, 2),
    ("New Zealand (Narrow)", 917.375, 7, 62.5, 5, 2),
    ("New Zealand (Gisborne)", 917.375, 11, 250.0, 5, 1),
    ("Portugal 433", 433.375, 9, 62.5, 6, 0),
    ("Portugal 868", 869.618, 7, 62.5, 6, 0),
    ("Slovakia", 869.618, 7, 62.5, 5, 2),
    ("Switzerland", 869.618, 8, 62.5, 8, 0),
    ("Thailand", 921.000, 7, 62.5, 5, 0),
    ("USA", 910.525, 7, 62.5, 5, 0),
    ("USA - Southern California", 927.875, 7, 62.5, 5, 3),
    ("Vietnam (Narrow)", 920.250, 8, 62.5, 5, 0),
    ("Vietnam (Deprecated)", 920.250, 11, 250.0, 5, 0),
]

DEFAULT_PRESET = "EU/UK (Narrow)"

# What this app accepts. The SX1262 covers 150..960 MHz. The MeshCore presets and the official
# app use SF7..SF12; SF5/SF6 need care (the SX1262 only does them with an implicit header and
# no other MeshCore node uses them), so they are left out on purpose.
SF_MIN, SF_MAX = 7, 12
CR_MIN, CR_MAX = 5, 8
POWER_MIN, POWER_MAX = 0, 22          # dBm, SX1262
BANDWIDTHS = (7.8, 10.4, 15.6, 20.8, 31.25, 41.7, 62.5, 125.0, 250.0, 500.0)   # kHz
FREQ_MIN, FREQ_MAX = 150.0, 960.0     # MHz


def preset_titles():
    return [p[0] for p in PRESETS]


def find_preset(title):
    for p in PRESETS:
        if p[0] == title:
            return p
    return None


def preset_radio(title):
    """{"freq", "sf", "bw", "cr"} of a preset; the default preset for an unknown title."""
    p = find_preset(title) or find_preset(DEFAULT_PRESET)
    return {"freq": p[1], "sf": p[2], "bw": p[3], "cr": p[4]}


def nearest_bandwidth(khz):
    """A listed bandwidth within 0.1 kHz of `khz` (the phone sends Hz: 7800, 41700), or None."""
    for b in BANDWIDTHS:
        if abs(b - khz) < 0.1:
            return b
    return None


def matching_preset(radio, prefer=None):
    """The title of a preset with exactly these freq/sf/bw/cr (`prefer` first), or None."""
    def same(p):
        return (abs(p[1] - float(radio["freq"])) < 0.0005 and p[2] == int(radio["sf"])
                and abs(p[3] - float(radio["bw"])) < 0.01 and p[4] == int(radio["cr"]))
    if prefer and find_preset(prefer) and same(find_preset(prefer)):
        return prefer
    for p in PRESETS:
        if same(p):
            return p[0]
    return None


def describe(radio):
    """"869.618MHz / SF8 / BW62.5 / CR8" -- the wording the preset list also uses."""
    return "%sMHz / SF%d / BW%s / CR%d" % (radio["freq"], radio["sf"], radio["bw"], radio["cr"])


def check_radio(radio):
    """(ok, error) for a custom configuration dict {"freq", "sf", "bw", "cr", ["power"]}."""
    if not isinstance(radio, dict):
        return (False, "radio settings must be a dict")
    try:
        freq, sf, bw, cr = float(radio["freq"]), int(radio["sf"]), float(radio["bw"]), int(radio["cr"])
    except (KeyError, TypeError, ValueError):
        return (False, "frequency, SF, bandwidth and coding rate are required")
    if not (FREQ_MIN <= freq <= FREQ_MAX):
        return (False, "frequency must be %s to %s MHz" % (FREQ_MIN, FREQ_MAX))
    if not (SF_MIN <= sf <= SF_MAX):
        return (False, "spreading factor must be %d to %d" % (SF_MIN, SF_MAX))
    if bw not in BANDWIDTHS:
        return (False, "bandwidth must be one of %s kHz" % ", ".join(str(b) for b in BANDWIDTHS))
    if not (CR_MIN <= cr <= CR_MAX):
        return (False, "coding rate must be 4/%d to 4/%d" % (CR_MIN, CR_MAX))
    if "power" in radio and not (POWER_MIN <= int(radio["power"]) <= POWER_MAX):
        return (False, "power must be %d to %d dBm" % (POWER_MIN, POWER_MAX))
    return (True, None)


def radio_kwargs(radio, sync_word=0x12, preamble=16):
    """The keyword arguments for the LoRa driver's begin(), from a settings radio dict."""
    ok, err = check_radio(radio)
    if not ok:
        raise ValueError(err)
    power = radio.get("power")
    return {
        "freq": float(radio["freq"]), "bw": float(radio["bw"]), "sf": int(radio["sf"]),
        "cr": int(radio["cr"]),
        "syncWord": sync_word, "preambleLength": preamble,
        "implicit": False, "crcOn": True,
        "tcxoVoltage": 3.0, "useRegulatorLDO": False, "blocking": True,
        "currentLimit": 140.0,
        "power": int(radio["power"]) if power is not None else POWER_MAX,
    }


def time_on_air_ms(payload_len, sf, bw_khz, cr, preamble=16, crc=True, implicit_header=False):
    """LoRa time on air in milliseconds (Semtech AN1200.13), for a packet of payload_len bytes.

    The app sleeps this long after a transmit without touching the SPI bus (polling it during
    TX collides with the LCD's DMA and wedges the radio), so it has to follow the configured
    modulation rather than one fixed preset. Low-data-rate optimisation is mandatory once a
    symbol lasts longer than 16 ms, which SF11/SF12 on the narrow bandwidths do.
    """
    t_sym = (1 << sf) / (bw_khz * 1000.0)              # seconds
    de = 1 if t_sym > 0.016 else 0
    t_pre = (preamble + 4.25) * t_sym
    num = 8 * payload_len - 4 * sf + 28 + 16 * (1 if crc else 0) - 20 * (1 if implicit_header else 0)
    den = 4 * (sf - 2 * de)
    # each block carries 4 bits and takes `cr` symbols (4/8: 8 symbols per block)
    n_payload = 8 + max(int(math.ceil(num / float(den))) * cr, 0)
    return int((t_pre + n_payload * t_sym) * 1000)
