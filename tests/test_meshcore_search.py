"""Desktop CPython tests for searching messages (F-UX-5).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_search.py
"""

from mcbadge_manager import MeshCoreManager as M


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_search():
    M._instance = None
    m = M.get_instance()
    pub = "cd" * 32
    _assert(m.add_contact(pub, "Alice")[0])
    m._messages["Public"] = [
        {"ts": 100, "sender": "Bob", "text": "Meet at the Fri3d tent", "incoming": True},
        {"ts": 300, "sender": "me", "text": "on my way to the tent", "incoming": False},
    ]
    m._dm_messages[pub] = [{"ts": 200, "sender": "Alice", "text": "Which TENT?", "incoming": True}]
    hits = m.search_messages("tent")
    _assert([h["ts"] for h in hits] == [300, 200, 100], hits)
    _assert(hits[1]["kind"] == "dm" and hits[1]["title"] == "Alice" and hits[1]["key"] == pub)
    _assert(hits[0]["sender"] == "me")
    _assert([h["ts"] for h in m.search_messages("tent bob")] == [100], "every word, sender counts")
    _assert(m.search_messages("  ") == [] and m.search_messages("nothere") == [])
    _assert(len(m.search_messages("tent", limit=2)) == 2)
    m._messages["gone"] = [{"ts": 400, "sender": "x", "text": "tent", "incoming": True}]
    _assert(all(h["key"] != "gone" for h in m.search_messages("tent")), "a deleted channel is skipped")
    print("search: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
