"""Desktop CPython tests for drafts per chat (F-UX-4).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_drafts.py
"""

from mcbadge_manager import MeshCoreManager as M


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_drafts():
    M._instance = None
    m = M.get_instance()
    events = []
    m.add_subscriber(lambda ev, data: events.append((ev, data)))
    _assert(m.get_draft("Public") == "")
    m.set_draft("Public", "half a thought")
    _assert(m.get_draft("Public") == "half a thought" and events[-1] == ("unread", ("Public",)))
    n = len(events)
    m.set_draft("Public", "half a thought")
    _assert(len(events) == n, "no event when nothing changed")
    m.set_draft("ab" * 32, "to a contact")
    _assert(m.get_draft("Public") == "half a thought", "drafts are per chat")
    m.set_draft("Public", "   ")
    _assert(m.get_draft("Public") == "", "only spaces is no draft")
    print("drafts: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
