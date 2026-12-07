"""Distance and direction to nodes that advertise a position (F-MP-1).

Pure Python, testable on the desktop. Great-circle distance (haversine) and the initial
bearing, which is what a person with a compass needs over the distances of a mesh.
"""

import math

EARTH_RADIUS_M = 6371000.0
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def valid(lat, lon):
    """A usable position: both numbers, in range, and not the 0,0 some firmware sends for
    "no position"."""
    try:
        lat = float(lat)
        lon = float(lon)
    except (TypeError, ValueError):
        return False
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    return not (lat == 0 and lon == 0)


def distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial bearing from point 1 to point 2, 0 = north, clockwise."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def compass(deg):
    return COMPASS[int((deg % 360) / 45 + 0.5) % 8]


def format_distance(m):
    if m < 1000:
        return "%d m" % int(round(m / 10.0) * 10) if m >= 100 else "%d m" % int(round(m))
    if m < 10000:
        return "%.1f km" % (m / 1000.0)
    return "%d km" % int(round(m / 1000.0))


def describe(own, lat, lon):
    """"1.2 km NE" from own = (lat, lon) to a node, or None when either position is unknown.
    Under 20 m there is no meaningful direction: "here"."""
    if own is None or not valid(own[0], own[1]) or not valid(lat, lon):
        return None
    d = distance_m(own[0], own[1], float(lat), float(lon))
    if d < 20:
        return "here"
    return "%s %s" % (format_distance(d), compass(bearing_deg(own[0], own[1], float(lat), float(lon))))


def distance_key(own, lat, lon):
    """For sorting: metres, or a large number when unknown (those go last)."""
    if own is None or not valid(own[0], own[1]) or not valid(lat, lon):
        return 1e12
    return distance_m(own[0], own[1], float(lat), float(lon))


def share_text(lat, lon):
    """Your position as a message (F-UX-3): readable, and a link a phone opens on a map. Five
    decimals is about a metre."""
    return "My position: %.5f, %.5f https://osm.org/?mlat=%.5f&mlon=%.5f#map=17/%.5f/%.5f" % (
        lat, lon, lat, lon, lat, lon)
