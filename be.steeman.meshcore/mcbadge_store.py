"""Small JSON file store for data that is too big or too often written for the preferences
file: chat histories, per conversation one file.

Writes go to a temporary file first and are then renamed over the target, so a power loss or
reset in the middle of a write leaves either the previous content or the new one, never half a
file (NF-5).

Pure Python and desktop-testable: the folder is given, and `os.rename`/`os.remove` are all it
needs from the platform.
"""

import os


def safe_name(s):
    """A filename-safe version of a key (a channel name or a hex public key)."""
    # Plain ASCII tests rather than str.isalnum(): MicroPython's str has no isalnum, which is
    # the kind of difference the desktop tests cannot see.
    out = []
    for b in str(s).encode("utf-8"):
        if (48 <= b <= 57) or (65 <= b <= 90) or (97 <= b <= 122) or b in (45, 46, 95):
            out.append(chr(b))            # 0-9 A-Z a-z  -  .  _
        else:
            out.append("_%02x" % b)
    name = "".join(out)
    if len(name) <= 80:
        return name                        # unchanged: existing files keep their names
    # Cut to fit: two long names with the same start must not share a file, so the cut
    # name ends in a checksum of the whole key.
    h = 0
    for b in str(s).encode("utf-8"):
        h = (h * 31 + b) & 0xFFFFFFFF
    return "%s~%08x" % (name[:71], h)


def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    try:
        os.rename(tmp, path)        # littlefs replaces the target in one step
    except OSError:
        # A filesystem whose rename refuses to overwrite: fall back to remove + rename,
        # which is two steps, but still never leaves a half-written file.
        try:
            os.remove(path)
        except OSError:
            pass
        os.rename(tmp, path)


class Store:
    """load(name, default) / save(name, data) of JSON documents in one folder."""

    def __init__(self, folder, json_module=None):
        self.folder = folder
        if json_module is None:
            import json as json_module   # ujson on the badge is imported as json as well
        self._json = json_module
        try:
            os.mkdir(folder)
        except OSError:
            pass                        # already there

    def path(self, name):
        return "%s/%s.json" % (self.folder, safe_name(name))

    def load(self, name, default):
        try:
            with open(self.path(name), "r") as f:
                return self._json.load(f)
        except Exception:
            return default

    def save(self, name, data):
        """Returns True when the file is on disk. Never raises: a failed history write must not
        take the radio worker down with it."""
        try:
            atomic_write(self.path(name), self._json.dumps(data))
            return True
        except Exception as e:
            print("MeshCore: could not save %s: %s" % (name, e))
            return False

    def remove(self, name):
        try:
            os.remove(self.path(name))
        except OSError:
            pass
