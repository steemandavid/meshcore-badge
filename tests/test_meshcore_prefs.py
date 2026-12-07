"""Desktop CPython test: nothing saved through one preferences object is lost by another.

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_prefs.py

MicroPythonOS's SharedPreferences loads its file when it is created, and edit().commit()
writes the whole file from that object's copy. The manager saves channels, contacts and
server data through fresh objects, but Settings kept the one it got at start-up: changing a
setting put back the file as it was then. On 2026-12-07 that had removed two imported
channels from badge #1 (the import adds channels first and settings after).
"""

import json
import sys
import types

FILES = {}


class FilePrefs:
    """The semantics of mpos.SharedPreferences that matter here, over an in-memory 'file'."""

    def __init__(self, appname, filename="config.json", defaults=None):
        self.filepath = "%s/%s" % (appname, filename)
        self.appdir = appname
        self.load()

    def load(self):
        self.data = json.loads(FILES.get(self.filepath, "{}"))

    def _get(self, key, default):
        return self.data.get(key, default)

    get_string = get_int = get_bool = _get

    def get_list(self, key, default=None):
        return list(self.data.get(key, default or []))

    def get_dict(self, key, default=None):
        return dict(self.data.get(key, default or {}))

    def edit(self):
        prefs = self

        class Editor:
            def __init__(self):
                self.temp = json.loads(json.dumps(prefs.data))

            def _put(self, key, value):
                self.temp[key] = value

            put_string = put_int = put_bool = put_list = put_dict = _put

            def commit(self):
                prefs.data = self.temp
                FILES[prefs.filepath] = json.dumps(self.temp)
                return True

        return Editor()


fake = types.ModuleType("mpos")
fake.SharedPreferences = FilePrefs
sys.modules["mpos"] = fake

import mcbadge_manager as mm                   # noqa: E402
from mcbadge_manager import MeshCoreManager as M  # noqa: E402


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def _stored(key):
    return json.loads(FILES.get(mm.NICKNAME_PREFS + "/config.json", "{}")).get(key)


def test_a_setting_does_not_undo_a_channel():
    FILES.clear()
    M._instance = None
    m = M.get_instance()
    ok, err = m.add_channel("crew", "")
    _assert(ok, err)
    _assert("#crew" in [c["name"] for c in _stored("channels")], _stored("channels"))
    _assert(m.set_setting("quiet_start", 22)[0])
    _assert("#crew" in [c["name"] for c in _stored("channels")],
            "changing a setting removed a channel: %r" % _stored("channels"))
    _assert(_stored("quiet_start") == 22)
    # and the other way round: a channel saved after a setting keeps the setting
    _assert(m.add_channel("testcrew", "")[0])
    _assert(_stored("quiet_start") == 22)
    # after a restart both are there
    M._instance = None
    m2 = M.get_instance()
    _assert(m2.get_channel("#crew") is not None and m2.get_channel("#testcrew") is not None)
    _assert(m2.get_setting("quiet_start") == 22)
    print("a setting does not undo a channel: ok")


def test_server_data_survives_a_setting():
    FILES.clear()
    M._instance = None
    m = M.get_instance()
    m._put_dict_item("server_ts", "ab" * 32, 1796626095)
    _assert(m.set_setting("quiet_end", 7)[0])
    _assert(_stored("server_ts") == {"ab" * 32: 1796626095}, _stored("server_ts"))
    print("server data survives a setting: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
