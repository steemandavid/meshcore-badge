"""Desktop CPython tests for distance and direction (F-MP-1).

Run:  PYTHONPATH=be.steeman.meshcore python3 tests/test_meshcore_geo.py
"""

import mcbadge_geo as g


def _assert(c, m=""):
    if not c:
        raise AssertionError(m)


def test_distance_and_bearing():
    # Ghent (Sint-Baafs) to Brussels (Grand-Place): about 50 km, east-southeast
    d = g.distance_m(51.0532, 3.7270, 50.8467, 4.3525)
    _assert(48000 < d < 50000, d)
    b = g.bearing_deg(51.0532, 3.7270, 50.8467, 4.3525)
    _assert(110 < b < 120, b)
    _assert(g.compass(b) == "SE" or g.compass(b) == "E", g.compass(b))
    _assert(g.compass(0) == "N" and g.compass(359) == "N" and g.compass(90) == "E" and g.compass(225) == "SW")
    # due north, 1 km
    _assert(abs(g.distance_m(51.0, 4.0, 51.0 + 1000 / 111195.0, 4.0) - 1000) < 2)
    print("distance and bearing: ok")


def test_text():
    _assert(g.format_distance(7.4) == "7 m" and g.format_distance(234) == "230 m")
    _assert(g.format_distance(1234) == "1.2 km" and g.format_distance(48700) == "49 km")
    own = (51.0, 4.0)
    _assert(g.describe(own, 51.0 + 1200 / 111195.0, 4.0) == "1.2 km N")
    _assert(g.describe(own, 51.00005, 4.0) == "here")
    _assert(g.describe(own, None, None) is None and g.describe(None, 51.0, 4.0) is None)
    _assert(g.describe(own, 0, 0) is None, "0,0 means no position")
    _assert(g.distance_key(own, None, 1) == 1e12)
    print("text: ok")


def test_share_text():
    t = g.share_text(51.0234, 3.5178)
    _assert(t.startswith("My position: 51.02340, 3.51780 https://osm.org/?mlat=51.02340&mlon=3.51780"), t)
    _assert(len(t) <= 150, "fits a message")
    _assert(len(g.share_text(-33.123456, -170.123456)) <= 150)
    print("share text: ok")


def test_manager_distances():
    from mcbadge_manager import MeshCoreManager as M
    M._instance = None
    m = M.get_instance()
    a = "aa" * 32
    b = "bb" * 32
    m._nodes[a] = {"pubkey": a, "lat": 51.0 + 1200 / 111195.0, "lon": 4.0, "seq": 1}
    m._nodes[b] = {"pubkey": b, "lat": None, "lon": None, "seq": 2}
    _assert(m.distance_text(m._nodes[a]) is None, "own position unknown")
    _assert(m.set_setting("lat", "51.0")[0] and m.set_setting("lon", "4.0")[0])
    _assert(m.distance_text(m._nodes[a]) == "1.2 km N", m.distance_text(m._nodes[a]))
    _assert(m.distance_text(m._nodes[b]) is None)
    # a contact without a position of its own uses what its node advertised
    _assert(m.add_contact(a, "far")[0])
    _assert(m.distance_text(m.get_contact(a)) == "1.2 km N")
    _assert(m.distance_key(m._nodes[a]) < m.distance_key(m._nodes[b]))
    print("manager distances: ok")


if __name__ == "__main__":
    n = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print("%d/%d tests passed" % (n, n))
