"""Desktop CPython tests for the JSON file store (chat histories).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_store.py
"""

import os
import tempfile

import mcbadge_store as ms


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_roundtrip_and_overwrite(d):
    st = ms.Store(os.path.join(d, "hist"))
    _assert(st.load("a", None) is None)
    _assert(st.load("a", {"x": 1}) == {"x": 1})
    _assert(st.save("a", {"x": 1, "t": ["hello"]}))
    _assert(st.load("a", None) == {"x": 1, "t": ["hello"]})
    _assert(st.save("a", {"x": 2}))
    _assert(st.load("a", None) == {"x": 2})
    _assert(not [n for n in os.listdir(st.folder) if n.endswith(".tmp")],
            "a leftover .tmp means the rename did not happen")
    st.remove("a")
    _assert(st.load("a", "gone") == "gone")
    st.remove("a")          # removing a missing file is not an error
    print("roundtrip: ok")


def test_interrupted_write_keeps_the_old_file(d):
    st = ms.Store(os.path.join(d, "atomic"))
    st.save("h", {"ok": 1})
    # simulate a reset mid-write: the temp file exists, the rename never happened
    with open(st.path("h") + ".tmp", "w") as f:
        f.write('{"ok": 2, "t": [1, 2')
    _assert(st.load("h", None) == {"ok": 1})
    st.save("h", {"ok": 3})
    _assert(st.load("h", None) == {"ok": 3})
    _assert(not [n for n in os.listdir(st.folder) if n.endswith(".tmp")])
    print("interrupted write: ok")


def test_corrupt_file_is_a_default_not_a_crash(d):
    st = ms.Store(os.path.join(d, "corrupt"))
    os.mkdir(st.folder) if not os.path.isdir(st.folder) else None
    with open(st.path("c"), "w") as f:
        f.write("{not json")
    _assert(st.load("c", []) == [])
    print("corrupt file: ok")


def test_names_are_filename_safe():
    _assert(ms.safe_name("#fri3dcamp") == "_23fri3dcamp")
    key = "3baba8c3f361f4d2739d07d1b71b0ea82788ec4b45fa85036ee9e8c9b6922c86"
    _assert(ms.safe_name(key) == key)
    _assert(ms.safe_name("a/b\\c:d*e") == "a_2fb_5cc_3ad_2ae")
    _assert(len(ms.safe_name("x" * 300)) == 80)
    _assert(ms.safe_name("café") == "caf_c3_a9")
    print("safe names: ok")


def test_save_never_raises(d):
    class Bad:
        def dumps(self, data):
            raise RuntimeError("boom")
    st = ms.Store(os.path.join(d, "bad"), json_module=Bad())
    _assert(st.save("x", {"a": 1}) is False)
    print("save never raises: ok")



def test_long_names_do_not_share_a_file():
    from mcbadge_store import safe_name
    a, b = safe_name("é" * 40 + "a"), safe_name("é" * 40 + "b")
    assert a != b and len(a) <= 80 and len(b) <= 80, (a, b)
    assert safe_name("dm-" + "ab" * 32) == "dm-" + "ab" * 32    # short names: unchanged
    print("long names do not share a file: ok")


if __name__ == "__main__":
    d = tempfile.mkdtemp(prefix="meshcore_store_")
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn(d) if fn.__code__.co_argcount else fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
