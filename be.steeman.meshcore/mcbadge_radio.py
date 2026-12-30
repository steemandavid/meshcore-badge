"""Radio driver compatibility for MeshCore.

Hardware-independent and unit-testable off-badge -- deliberately free of `mpos`, `lvgl` and
`drivers` imports at module level, so the translation logic can be exercised on a desktop
with fake chip objects.

The board constructs the radio and hands it to us as `LoRaManager.radioChip`, so the driver
class is the OS's choice. Released MicroPythonOS builds use `drivers.lora.sx1262.SX1262`
with the camelCase API this app calls. The upstream `lora.SX1262` driver configures with
`configure(lora_cfg)` and uses low-level receive/send calls (`start_recv`, `poll_recv`,
`prepare_send`, `start_send`, `poll_send`). `adapt()` returns a legacy chip unchanged and
wraps an upstream chip in `_UpstreamAdapter`, which presents the camelCase API the rest of
this app uses.
"""

# IRQ bit positions and the error-code table are fixed by the SX1262 itself, so they are
# identical in both drivers. These are the fallback for when the chip object does not carry
# them (a fake in tests, or a driver without the legacy constants).
_TX_DONE = 1 << 0
_RX_DONE = 1 << 1

_STATUS = {
    0: "ERR_NONE",
    -1: "ERR_UNKNOWN",
    -6: "ERR_RX_TIMEOUT",
    -7: "ERR_CRC_MISMATCH",
    -804: "ERR_INVALID_DATA",
}


class _Consts:
    """Constant carrier used when the driver class does not export its own."""
    TX_DONE = _TX_DONE
    RX_DONE = _RX_DONE
    STATUS = _STATUS


def consts(chip):
    """Return an object exposing TX_DONE / RX_DONE / STATUS for `chip`."""
    if chip is not None and hasattr(chip, "RX_DONE") and hasattr(chip, "STATUS"):
        return chip
    return _Consts


def status_name(chip, err):
    """Human-readable name for a driver error code, tolerating an unknown code."""
    table = getattr(consts(chip), "STATUS", _STATUS)
    try:
        return table[err]
    except (KeyError, TypeError):
        return "ERR_%s" % (err,)


def is_legacy(chip):
    """True if `chip` already speaks the camelCase API this app calls."""
    return hasattr(chip, "getIrqStatus")


def to_lora_cfg(kw):
    """Translate this app's begin() keywords into an upstream `lora_cfg` dict.

    Only the keys upstream's `configure()` actually reads are emitted; constructor-time
    settings (tcxoVoltage, currentLimit, useRegulatorLDO) belong to the board. Our `freq` is
    MHz and upstream's `freq_khz` is kHz; `cr` and upstream's `coding_rate` are both the
    denominator of 4/N; `bw` is kHz in both.
    """
    cfg = {}
    if "freq" in kw:
        cfg["freq_khz"] = int(round(kw["freq"] * 1000))
    for ours, theirs in (("sf", "sf"), ("bw", "bw"), ("cr", "coding_rate"),
                         ("syncWord", "syncword"), ("preambleLength", "preamble_len"),
                         ("power", "output_power")):
        if ours in kw:
            cfg[theirs] = kw[ours]
    return cfg


class _UpstreamAdapter:
    """Presents an upstream `lora.SX1262` through the camelCase API the app calls."""

    def __init__(self, chip):
        self._chip = chip
        self._pending_pkt = None
        self._pending_err = None
        self._last_irq_flags = 0

    def __getattr__(self, name):
        return getattr(self._chip, name)

    @property
    def irq(self):
        """The DIO1 pin for the cheap 'is anything pending' check that avoids an SPI read."""
        return getattr(self._chip, "_dio1", None)

    def reinit(self):
        """Re-sync the driver after an external hardware reset cleared the chip.

        Legacy drivers reconfigure everything in begin(); the upstream driver split its
        reset-time setup (TCXO, DIO2 RF switch, IRQ routing) into construction, so the board
        adapter exposes reinit() to run that setup again.
        """
        fn = getattr(self._chip, "reinit", None)
        if fn is None:
            raise RuntimeError("LoRa driver cannot reinitialize after a hardware reset")
        self._pending_pkt = None
        self._pending_err = None
        self._last_irq_flags = 0
        fn()

    def begin(self, **kw):
        """Configure for MeshCore. Returns 0 on success, matching the legacy driver."""
        self._chip.standby()
        self._chip.configure(to_lora_cfg(kw))
        self._chip.calibrate_image()
        return 0

    def setBlockingCallback(self, blocking, callback=None):
        """Clear or set the user IRQ callback; arm continuous RX for non-blocking mode."""
        self._chip.set_irq_callback(callback)
        if not blocking:
            self.startReceive()

    def setDio2AsRfSwitch(self, enable):
        """The board sets DIO2 RF-switch mode at construction (and reinit restores it)."""
        return None

    def sleep(self, retainConfig=True):
        return self._chip.sleep(warm_start=retainConfig)

    def getIrqStatus(self):
        flags = self._chip._get_irq()
        self._last_irq_flags = flags
        return flags

    def _poll_packet(self):
        if self._pending_err is not None:
            return
        before = getattr(self._chip, "crc_errors", 0)
        res = self._chip.poll_recv()
        if res is not None and res is not True and res is not False:
            self._pending_pkt = res
            self._pending_err = 0
        else:
            self._pending_pkt = None
            if getattr(self._chip, "crc_errors", 0) != before:
                self._pending_err = -7
            elif self._last_irq_flags & 0x0200:
                self._pending_err = -6
            else:
                self._pending_err = 0

    def getRSSI(self):
        self._poll_packet()
        pkt = self._pending_pkt
        return getattr(pkt, "rssi", None) if pkt is not None else None

    def getSNR(self):
        self._poll_packet()
        pkt = self._pending_pkt
        if pkt is None or getattr(pkt, "snr", None) is None:
            return None
        return pkt.snr / 4.0

    def recv(self, len_=0):
        self._poll_packet()
        pkt = self._pending_pkt
        err = self._pending_err
        self._pending_pkt = None
        self._pending_err = None
        if pkt is not None:
            return (bytes(pkt), 0)
        return (b"", err)

    def _finish_send(self):
        if not getattr(self._chip, "_tx", False):
            return
        import time
        for _ in range(30):
            res = self._chip.poll_send()
            if res is not True:
                return res
            time.sleep(0.01)
        raise RuntimeError("LoRa TX did not complete")

    def clearIrqStatus(self):
        self._pending_pkt = None
        self._pending_err = None
        self._last_irq_flags = 0
        if getattr(self._chip, "_tx", False):
            self._finish_send()
        else:
            self._chip._clear_irq()

    def startReceive(self):
        self._pending_pkt = None
        self._pending_err = None
        self._last_irq_flags = 0
        self._finish_send()
        self._chip.start_recv(continuous=True)

    def getStatus(self):
        try:
            mode, cmd = self._chip._get_status()
        except Exception:
            return 0x00
        return ((mode << 4) | (cmd << 1)) & 0xFF

    def send(self, data):
        if not isinstance(data, (bytes, bytearray)):
            return (0, -1)
        self._pending_pkt = None
        self._pending_err = None
        self._last_irq_flags = 0
        self._chip.prepare_send(data)
        self._chip.start_send()
        return (len(data), 0)


def adapt(chip):
    """Return `chip` speaking this app's radio API, wrapping it only if it needs it."""
    if chip is None or is_legacy(chip):
        return chip
    return _UpstreamAdapter(chip)


def lock_acquire(name):
    """Claim the shared radio, if the running OS arbitrates it."""
    try:
        from mpos import LoRaManager
    except Exception:
        return True
    fn = getattr(LoRaManager, "acquire", None)
    if fn is None:
        return True
    try:
        return bool(fn(name))
    except Exception as e:
        print("MeshCoreRadio: LoRaManager.acquire failed, proceeding:", repr(e))
        return True


def lock_holder():
    """Name of the app currently holding the radio, or None if unknown/unarbitrated."""
    try:
        from mpos import LoRaManager
        return getattr(LoRaManager, "holder", None)
    except Exception:
        return None


def lock_release(name):
    """Give the shared radio back. No-op on an OS that does not arbitrate it."""
    try:
        from mpos import LoRaManager
    except Exception:
        return
    fn = getattr(LoRaManager, "release", None)
    if fn is None:
        return
    try:
        fn(name)
    except Exception as e:
        print("MeshCoreRadio: LoRaManager.release failed:", repr(e))
