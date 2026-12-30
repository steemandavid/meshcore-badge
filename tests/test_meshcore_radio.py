"""Desktop CPython tests for mcbadge_radio.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_radio.py

Fakes stand in for the released legacy driver and the upstream lora.SX1262 low-level
driver so the translation can be checked without a badge.
"""

import mcbadge_radio
from mcbadge_radio import (
    adapt, consts, is_legacy, lock_acquire, lock_holder, lock_release,
    status_name, to_lora_cfg,
)


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


class FakeLegacy:
    """Stands in for drivers.lora.sx1262.SX1262 (camelCase API, releases through 0.25.x)."""
    TX_DONE = 1
    RX_DONE = 2
    STATUS = {0: "ERR_NONE", -6: "ERR_RX_TIMEOUT"}

    def getIrqStatus(self):
        return 2


class FakePacket(bytearray):
    def __init__(self, data, rssi, snr):
        super().__init__(data)
        self.rssi = rssi
        self.snr = snr


class FakeUpstream:
    """Stands in for the upstream lora.SX1262 low-level driver."""

    def __init__(self):
        self.calls = []
        self.cfg = None
        self.callback = "unset"
        self._dio1 = "dio1-pin"
        self._tx = False
        self.crc_errors = 0
        self.poll_result = True
        self.poll_crc_inc = 0
        self.irq_flags = 2
        self.status = (5, 1)
        self.tx_poll_results = []
        self.slept = None
        self.prepared = None
        self.start_recv_calls = []
        self.clear_count = 0
        self.reinit_calls = 0

    def standby(self):
        self.calls.append("standby")

    def configure(self, cfg):
        self.calls.append(("configure", cfg))
        self.cfg = cfg

    def calibrate_image(self):
        self.calls.append("calibrate_image")

    def start_recv(self, continuous=False, timeout_ms=None, rx_length=0xFF):
        self.calls.append(("start_recv", continuous))
        self.start_recv_calls.append(continuous)

    def poll_recv(self):
        self.calls.append("poll_recv")
        if self.poll_crc_inc:
            self.crc_errors += self.poll_crc_inc
            self.poll_crc_inc = 0
        return self.poll_result

    def prepare_send(self, data):
        self.calls.append(("prepare_send", bytes(data)))
        self.prepared = bytes(data)

    def start_send(self):
        self.calls.append("start_send")
        self._tx = True
        return True

    def poll_send(self):
        self.calls.append("poll_send")
        if self.tx_poll_results:
            res = self.tx_poll_results.pop(0)
            if res is not True:
                self._tx = False
            return res
        self._tx = False
        return False

    def sleep(self, warm_start=True):
        self.calls.append(("sleep", warm_start))
        self.slept = warm_start

    def set_irq_callback(self, cb):
        self.calls.append(("set_irq_callback", cb))
        self.callback = cb

    def _get_irq(self):
        self.calls.append("_get_irq")
        return self.irq_flags

    def _clear_irq(self):
        self.calls.append("_clear_irq")
        self.clear_count += 1

    def _get_status(self):
        self.calls.append("_get_status")
        if isinstance(self.status, Exception):
            raise self.status
        return self.status

    def reinit(self):
        self.calls.append("reinit")
        self.reinit_calls += 1


# --- constants ------------------------------------------------------------------- #

def test_consts_reads_them_off_whichever_driver_we_were_handed():
    _assert(consts(FakeLegacy()).RX_DONE == 2)
    _assert(consts(FakeUpstream()).RX_DONE == 2)
    _assert(FakeLegacy.RX_DONE == 2)


def test_consts_falls_back_when_the_chip_carries_nothing():
    class Bare:
        pass
    _assert(consts(Bare()).RX_DONE == 2)
    _assert(consts(None).TX_DONE == 1)


def test_status_name_tolerates_an_unknown_code():
    chip = FakeLegacy()
    _assert(status_name(chip, 0) == "ERR_NONE")
    _assert(status_name(chip, -6) == "ERR_RX_TIMEOUT")
    _assert(status_name(chip, -999) == "ERR_-999", status_name(chip, -999))
    _assert(status_name(None, -6) == "ERR_RX_TIMEOUT")


# --- driver detection ------------------------------------------------------------- #

def test_is_legacy_and_adapt_pass_through():
    legacy = FakeLegacy()
    _assert(is_legacy(legacy))
    _assert(adapt(legacy) is legacy)
    _assert(adapt(None) is None)


def test_adapt_wraps_the_upstream_driver():
    chip = FakeUpstream()
    _assert(not is_legacy(chip))
    a = adapt(chip)
    _assert(a is not chip)
    _assert(a.getIrqStatus() == 2)
    _assert(chip.calls == ["_get_irq"], chip.calls)


# --- upstream adapter ------------------------------------------------------------- #

def test_begin_standby_configure_and_calibrates_image():
    chip = FakeUpstream()
    a = adapt(chip)
    _assert(a.begin(**MESHCORE_RADIO) == 0)
    _assert(chip.calls[0] == "standby", chip.calls)
    _assert(chip.calls[1][0] == "configure", chip.calls)
    _assert(chip.calls[2] == "calibrate_image", chip.calls)
    _assert(chip.cfg["freq_khz"] == 869618)


def test_setBlockingCallback_arms_continuous_rx_without_a_user_callback():
    chip = FakeUpstream()
    a = adapt(chip)
    a.setBlockingCallback(False, None)
    _assert(chip.callback is None)
    _assert(chip.start_recv_calls == [True], chip.start_recv_calls)
    a.setBlockingCallback(False, "cb")
    _assert(chip.callback == "cb")


def test_setDio2AsRfSwitch_is_a_no_op_but_must_not_raise():
    _assert(adapt(FakeUpstream()).setDio2AsRfSwitch(False) is None)


def test_sleep_maps_retainConfig_to_warm_start():
    chip = FakeUpstream()
    adapt(chip).sleep(retainConfig=False)
    _assert(chip.slept is False, chip.slept)
    adapt(chip).sleep(retainConfig=True)
    _assert(chip.slept is True, chip.slept)


def test_irq_exposes_the_dio1_pin():
    _assert(adapt(FakeUpstream()).irq == "dio1-pin")


def test_unknown_attributes_fall_through_to_the_chip():
    chip = FakeUpstream()
    chip.STATUS = FakeLegacy.STATUS
    a = adapt(chip)
    _assert(a.STATUS is FakeLegacy.STATUS)
    _assert(consts(a).RX_DONE == 2)


def test_poll_packet_reads_once_and_scales_snr_from_quarter_db():
    chip = FakeUpstream()
    chip.poll_result = FakePacket(b"hello", -42, 30)  # 30 quarter-dB = 7.5 dB
    a = adapt(chip)
    _assert(a.getRSSI() == -42, a.getRSSI())
    _assert(a.getSNR() == 7.5, a.getSNR())
    msg, err = a.recv()
    _assert(msg == b"hello" and err == 0, (msg, err))
    _assert(chip.calls.count("poll_recv") == 1, chip.calls)


def test_poll_packet_reports_crc_error_and_timeout():
    chip = FakeUpstream()
    chip.poll_result = True
    chip.poll_crc_inc = 1
    a = adapt(chip)
    msg, err = a.recv()
    _assert(msg == b"" and err == -7, (msg, err))

    chip = FakeUpstream()
    chip.poll_result = True
    chip.irq_flags = 0x0200
    a = adapt(chip)
    a.getIrqStatus()
    msg, err = a.recv()
    _assert(msg == b"" and err == -6, (msg, err))


def test_send_starts_tx_and_returns_legacy_tuple():
    chip = FakeUpstream()
    a = adapt(chip)
    _assert(a.send(b"abc") == (3, 0))
    _assert(chip.prepared == b"abc", chip.prepared)
    _assert(("prepare_send", b"abc") in chip.calls and "start_send" in chip.calls)


def test_clearIrqStatus_finishes_tx_before_clearing_irq():
    chip = FakeUpstream()
    chip.tx_poll_results = [True, 12345]
    chip._tx = True
    a = adapt(chip)
    a.clearIrqStatus()
    _assert(chip.calls.count("poll_send") == 2, chip.calls)
    _assert(chip.clear_count == 0, chip.clear_count)
    _assert(chip._tx is False)

    chip = FakeUpstream()
    a = adapt(chip)
    a.clearIrqStatus()
    _assert(chip.clear_count == 1 and "poll_send" not in chip.calls, chip.calls)


def test_startReceive_finishes_tx_then_arms_continuous_rx():
    chip = FakeUpstream()
    chip.tx_poll_results = [999]
    chip._tx = True
    a = adapt(chip)
    a.startReceive()
    _assert("poll_send" in chip.calls and chip.start_recv_calls == [True], chip.calls)

    chip = FakeUpstream()
    a = adapt(chip)
    a.startReceive()
    _assert("poll_send" not in chip.calls and chip.start_recv_calls == [True], chip.calls)


def test_getStatus_synthesizes_the_legacy_status_byte():
    chip = FakeUpstream()
    chip.status = (5, 2)
    _assert(adapt(chip).getStatus() == 0x54)
    chip.status = (0, 0)
    _assert(adapt(chip).getStatus() == 0x00)
    chip.status = RuntimeError("status error")
    _assert(adapt(chip).getStatus() == 0x00)


def test_reinit_delegates_to_the_driver_and_requires_support():
    chip = FakeUpstream()
    a = adapt(chip)
    a.reinit()
    _assert(chip.reinit_calls == 1, chip.reinit_calls)

    class NoReinit:
        pass
    try:
        adapt(NoReinit()).reinit()
        raise AssertionError("expected RuntimeError")
    except RuntimeError:
        pass


# --- begin() / lora_cfg translation ------------------------------------------------ #

MESHCORE_RADIO = dict(
    freq=869.618, bw=62.5, sf=8, cr=8, syncWord=0x12, preambleLength=16,
    implicit=False, crcOn=True, tcxoVoltage=3.0,
    useRegulatorLDO=False, blocking=True, currentLimit=140.0, power=22,
)


def test_to_lora_cfg_converts_units_and_names():
    cfg = to_lora_cfg(MESHCORE_RADIO)
    _assert(cfg["freq_khz"] == 869618, cfg["freq_khz"])
    _assert(cfg["sf"] == 8)
    _assert(cfg["bw"] == 62.5)
    _assert(cfg["coding_rate"] == 8)
    _assert(cfg["syncword"] == 0x12)
    _assert(cfg["preamble_len"] == 16)
    _assert(cfg["output_power"] == 22)


def test_to_lora_cfg_drops_keys_upstream_would_silently_ignore():
    cfg = to_lora_cfg(MESHCORE_RADIO)
    for k in ("tcxoVoltage", "currentLimit", "useRegulatorLDO", "blocking",
              "crcOn", "implicit", "freq", "cr", "syncWord", "preambleLength", "power"):
        _assert(k not in cfg, k)


def test_to_lora_cfg_emits_only_what_was_given():
    _assert(to_lora_cfg({}) == {})
    _assert(to_lora_cfg({"sf": 7}) == {"sf": 7})


# --- framework lock --------------------------------------------------------------- #

def test_lock_calls_are_noops_without_the_framework():
    _assert(lock_acquire("meshcore") is True)
    _assert(lock_holder() is None)
    lock_release("meshcore")


class _FakeLoRaManager:
    holder = None
    _granted = True
    released = []

    @staticmethod
    def acquire(name):
        return _FakeLoRaManager._granted

    @staticmethod
    def release(name):
        _FakeLoRaManager.released.append(name)


def _with_fake_mpos(fn):
    """Install a fake `mpos` module so the lock helpers take their framework path."""
    import sys
    import types
    mod = types.ModuleType("mpos")
    mod.LoRaManager = _FakeLoRaManager
    had = sys.modules.get("mpos")
    sys.modules["mpos"] = mod
    try:
        fn()
    finally:
        if had is None:
            del sys.modules["mpos"]
        else:
            sys.modules["mpos"] = had


def test_lock_uses_the_framework_when_it_exposes_one():
    def body():
        _FakeLoRaManager._granted = True
        _FakeLoRaManager.released = []
        _assert(lock_acquire("meshcore") is True)
        lock_release("meshcore")
        _assert(_FakeLoRaManager.released == ["meshcore"])

        _FakeLoRaManager._granted = False
        _FakeLoRaManager.holder = "lora_chat"
        _assert(lock_acquire("meshcore") is False)
        _assert(lock_holder() == "lora_chat")
        _FakeLoRaManager.holder = None
    _with_fake_mpos(body)


def test_a_throwing_framework_lock_does_not_brick_the_app():
    class Throwing:
        holder = None

        @staticmethod
        def acquire(name):
            raise RuntimeError("boom")

        @staticmethod
        def release(name):
            raise RuntimeError("boom")

    import sys
    import types
    mod = types.ModuleType("mpos")
    mod.LoRaManager = Throwing
    had = sys.modules.get("mpos")
    sys.modules["mpos"] = mod
    try:
        _assert(lock_acquire("meshcore") is True)
        lock_release("meshcore")
    finally:
        if had is None:
            del sys.modules["mpos"]
        else:
            sys.modules["mpos"] = had


def test_module_imports_nothing_hardware_specific_at_load():
    src = open(mcbadge_radio.__file__).read()
    for bad in ("\nimport mpos", "\nfrom mpos", "\nimport lvgl",
                "\nfrom drivers", "\nimport machine"):
        _assert(bad not in src, bad)


def _run_all():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok   %s" % t.__name__)
    print("\n%d/%d tests passed" % (len(tests), len(tests)))


if __name__ == "__main__":
    _run_all()
