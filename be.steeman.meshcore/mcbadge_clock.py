"""What time is it on a badge that has no clock of its own?

A badge without WiFi starts at 2000-01-01 and counts from there, so time.time() is only an
uptime. And MicroPython on the ESP32 counts its epoch from 2000, also when the clock is right:
time.time() is then 946684800 below the Unix time the mesh uses, and time.localtime() wants
seconds since 2000 as well. wall_s() and local() are the only places that cross that line. Message times, date lines, retention and quiet hours all need the real time. Nodes that
do have it (repeaters with GPS or NTP, phones) put a real timestamp in every advert; from two
adverts of two different nodes that agree, the offset between uptime and real time follows.
One node alone is not enough: a repeater whose clock is wrong (or someone sending adverts
with a wrong time) would otherwise set the badge's time by advertising twice. A phone paired
over Bluetooth sets the time directly (Clock.set).

Nothing here touches hardware, so it is tested on the desktop.
"""

# Everything before 2023-11-14 is "not a real time": an unset clock, a packet from one, or a
# damaged packet. (The uptime of a badge would take 54 years to reach it.)
MIN_REAL_EPOCH = 1699920000
MAX_SKEW_S = 120           # two adverts count as agreeing when their offsets are this close:
                           # node clocks in the field are tens of seconds apart (5 s never
                           # agreed in two days, 2026-12-15); 10 minutes off still does not
AGREE_NEEDED = 2
MAX_OFFSET_AGE_S = 3 * 24 * 3600    # an offset is trusted for this long without a new advert


UNIX_AT_2000 = 946684800      # 2000-01-01 in Unix seconds: a whole number of days
_epoch_offset = None


def epoch_offset():
    """What to add to time.time() to get Unix seconds: 946684800 where the platform's epoch is
    2000 (MicroPython on the ESP32), 0 where it is 1970 (the desktop)."""
    global _epoch_offset
    if _epoch_offset is None:
        import time
        try:
            _epoch_offset = UNIX_AT_2000 if time.gmtime(0)[0] == 2000 else 0
        except Exception:
            _epoch_offset = 0
    return _epoch_offset


def wall_s():
    """The platform's clock in Unix seconds: the real time once the OS knows it (WiFi, NTP),
    otherwise somewhere in 2000 (not is_real)."""
    import time
    return int(time.time()) + epoch_offset()


_tz_cache = (None, 0, 0, 0)     # (POSIX TZ, offset_s, valid_from, valid_until), platform seconds


def _os_tz_offset(t):
    """The UTC offset of the OS's time zone setting (Settings, Timezone) at platform time t,
    or None off the badge. MicroPython's own time.localtime() ignores that setting: only
    mpos.time.localtime() (the status bar clock) applies it, and only for "now". The offset
    is cached for the interval it is valid (until the next DST change): computing it
    allocates some 3 KB."""
    global _tz_cache
    try:
        from mpos import TimeZone
        import localPTZtime
    except ImportError:
        return None
    try:
        if not TimeZone.timezone_preference:
            TimeZone.refresh_timezone_preference()
        ptz = TimeZone.timezone_to_posix_time_zone(TimeZone.timezone_preference)
        cptz, offset, valid_from, valid_until = _tz_cache
        if cptz != ptz or not (valid_from <= t < valid_until):
            offset, _isdst, valid_from, valid_until = localPTZtime.tzoffset(t, ptz)
            _tz_cache = (ptz, offset, valid_from, valid_until)
        return offset
    except Exception:
        return None


def local(epoch):
    """The local time tuple of a Unix timestamp, in the badge's time zone (the OS setting),
    on any platform."""
    import time
    t = int(epoch) - epoch_offset()
    offset = _os_tz_offset(t)
    if offset is None:
        return time.localtime(t)
    return time.gmtime(t + offset)


def is_real(epoch):
    """True when a timestamp is a wall-clock time and not an uptime or garbage."""
    try:
        return epoch is not None and epoch >= MIN_REAL_EPOCH
    except TypeError:
        return False


def format_time(epoch, with_seconds=False):
    """"05:04" or "" when the time is not real. In the OS's time zone."""
    if not is_real(epoch):
        return ""
    t = local(epoch)
    if with_seconds:
        return "%02d:%02d:%02d" % (t[3], t[4], t[5])
    return "%02d:%02d" % (t[3], t[4])


def day_number(epoch):
    """The local day of a real timestamp, or None."""
    if not is_real(epoch):
        return None
    t = local(epoch)
    return t[0] * 10000 + t[1] * 100 + t[2]


def format_day(epoch, today=None):
    """"Today", "Yesterday" or a date, for the date lines between messages."""
    if not is_real(epoch):
        return ""
    t = local(epoch)
    if today is None:
        today = wall_s()
    d = local(today)
    if (t[0], t[1], t[2]) == (d[0], d[1], d[2]):
        return "Today"
    if (t[0], t[1], t[2]) == (d[0], d[1], d[2] - 1) or _days_between(t, d) == 1:
        return "Yesterday"
    return "%d-%02d-%02d" % (t[0], t[1], t[2])


def _days_between(a, b):
    """Whole local days from tuple a to tuple b (b later than a)."""
    import time
    try:
        return (time.mktime(b[:3] + (12, 0, 0, 0, 0, -1)) - time.mktime(a[:3] + (12, 0, 0, 0, 0, -1))) // 86400
    except Exception:
        return 999


class Clock:
    """The real time, once it is known from adverts (or once the OS has synced the clock).

    wall is wall_s(): the platform's clock in Unix seconds; uptime_s is time.ticks_ms() / 1000.
    """

    def __init__(self):
        self.offset_s = None        # real time = uptime_s + offset_s
        self.offset_uptime = None   # the uptime at which the offset was (last) confirmed
        self._samples = []          # offsets seen once, waiting for a second one that agrees

    def observe(self, advert_ts, uptime_s, wall, source=None):
        """Feed in an advert's timestamp; `source` is who sent it (a public key). Returns True
        when the real time became known just now. Two samples only agree when they come from
        different sources (None counts as a source of its own each time)."""
        if is_real(wall):
            return False                    # the OS knows the time; nothing to learn
        if not is_real(advert_ts) or uptime_s is None:
            return False
        offset = advert_ts - uptime_s
        if self.offset_s is not None and abs(offset - self.offset_s) <= MAX_SKEW_S:
            self.offset_uptime = uptime_s    # confirmed; kept steady, not moved to each node's clock
            return False
        for other, who in self._samples:
            if abs(offset - other) <= MAX_SKEW_S and (source is None or who != source):
                self.offset_s, self.offset_uptime = (offset + other) // 2, uptime_s
                self._samples = []
                return True
        # one sample per source: a node's newer advert replaces its older one
        self._samples = [x for x in self._samples if source is None or x[1] != source]
        self._samples.append((offset, source))
        del self._samples[:-8]
        return False

    def set(self, epoch, uptime_s):
        """Take the time from a trusted source (the paired phone): known at once."""
        if not is_real(epoch) or uptime_s is None:
            return False
        self.offset_s, self.offset_uptime = epoch - uptime_s, uptime_s
        self._samples = []
        return True

    def now(self, wall, uptime_s):
        """The real time as an epoch, or None when it is not known (well enough)."""
        if is_real(wall):
            return wall
        if self.offset_s is None or uptime_s is None:
            return None
        if self.offset_uptime is not None and uptime_s < self.offset_uptime - 2:
            # The uptime went backwards: the badge was rebooted, and uptime + offset is no
            # longer the time. An offset is only good for the boot it was learned in.
            self.offset_s = self.offset_uptime = None
            self._samples = []
            return None
        if uptime_s - self.offset_uptime > MAX_OFFSET_AGE_S:
            return None                     # not confirmed for three days: do not trust it
        return int(uptime_s + self.offset_s)
