#!/usr/bin/env python3
"""Copy the app to a badge over USB and prove that every file arrived intact.

`mpremote fs cp -r` copies whatever is in the app folder, __pycache__ included, and says nothing
about whether the bytes on the badge are the bytes on disk. This uploads only the shippable
files, then hashes each of them ON the badge and compares with the local SHA-256.

The port must be a /dev/serial/by-id/ path: ttyACMx and ttyUSBx numbers are handed out in plug
order, so they point at another badge after a replug.

    python3 tools/deploy.py /dev/serial/by-id/<id> [--app be.steeman.meshcore] [--check-only]

The app keeps running while this copies files over it, so restart it afterwards (or reboot the
badge) to run the new code. The launcher's app list is refreshed at the end, so a newly
installed app shows up without a power-cycle.
"""
import hashlib
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK = "MESHDEPLOY"
LINE = re.compile(r"^%s ([0-9a-f]{64}) (\S.*)$" % MARK)
TIMEOUT = 90

# Runs on the badge. __pycache__ is skipped: the badge writes it itself. remote_app is passed
# in as a plain path without the ":" that mpremote uses to mark a remote path.
HASH_SCRIPT = """
import binascii, hashlib, os
APP = "{app}"
def walk(d):
    # os.walk is not in this MicroPython build; 0x4000 is S_IFDIR
    for n in sorted(os.listdir(d)):
        if n == "__pycache__":
            continue
        p = d + "/" + n
        if os.stat(p)[0] & 0x4000:
            walk(p)
            continue
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            while True:
                b = fh.read(4096)
                if not b:
                    break
                h.update(b)
        print("{mark}", binascii.hexlify(h.digest()).decode(), p[len(APP) + 1:])
walk(APP)
"""


def mpremote(port, *args):
    """Run one mpremote command; returns (returncode, output)."""
    cmd = ["mpremote", "connect", port] + list(args)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except FileNotFoundError:
        sys.exit("mpremote is not installed (pip install mpremote)")
    except subprocess.TimeoutExpired:
        sys.exit("mpremote timed out: %s" % " ".join(args))
    return p.returncode, p.stdout + p.stderr


def shippable(appdir):
    """[(relative path, absolute path)] of everything that goes to the badge, in a stable order."""
    out = []
    for cur, dirs, files in os.walk(appdir):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if f.endswith(".pyc"):
                continue
            rel = os.path.relpath(os.path.join(cur, f), appdir).replace(os.sep, "/")
            out.append((rel, os.path.join(cur, f)))
    return out


def remote_hashes(port, remote_app):
    """{relative path: sha256 hex} of the app's files as they are on the badge."""
    rc, out = mpremote(port, "exec", HASH_SCRIPT.format(app=remote_app.lstrip(":"), mark=MARK))
    found = {}
    for line in out.splitlines():
        m = LINE.match(line.strip())
        if m:
            found[m.group(2)] = m.group(1)
    if not found:
        # No marker line at all means the script did not run (busy port, no badge, ...).
        sys.exit("no files hashed on the badge (is it connected and in app mode?).\n" + out.strip())
    return found


def main():
    args = sys.argv[1:]
    app = "be.steeman.meshcore"
    check_only = False
    if "--app" in args:
        i = args.index("--app")
        app = args[i + 1]
        del args[i:i + 2]
    if "--check-only" in args:
        args.remove("--check-only")
        check_only = True
    if len(args) != 1:
        sys.exit(__doc__)
    port = args[0]
    if not port.startswith("/dev/serial/by-id/"):
        sys.exit("%s is not a /dev/serial/by-id/ path; run `ls /dev/serial/by-id/` and use one of "
                 "those (ttyACMx/ttyUSBx numbers change between sessions)." % port)
    if not os.path.exists(port):
        sys.exit("%s does not exist; run `ls /dev/serial/by-id/`" % port)

    appdir = os.path.join(ROOT, app)
    files = shippable(appdir)
    if not files:
        sys.exit("nothing to deploy in %s" % appdir)
    remote_app = ":/apps/" + app
    local = {rel: hashlib.sha256(open(path, "rb").read()).hexdigest() for rel, path in files}

    if check_only:
        print("checking %s on the badge as %s" % (app, remote_app))
    else:
        print("deploying %s (%d files) to %s" % (app, len(files), port))
        # Every directory first (the app folder itself included), so a file copy never lands in
        # a folder that does not exist yet. mkdir fails when it already exists: fine.
        dirs = sorted({os.path.dirname(rel) for rel, _ in files})
        for d in [""] + [d for d in dirs if d]:
            mpremote(port, "fs", "mkdir", "%s/%s" % (remote_app, d) if d else remote_app)
        for rel, path in files:
            rc, out = mpremote(port, "fs", "cp", path, "%s/%s" % (remote_app, rel))
            if rc != 0:
                sys.exit("could not copy %s:\n%s" % (rel, out.strip()))

    found = remote_hashes(port, remote_app)
    bad = 0
    for rel, digest in local.items():
        if rel not in found:
            print("  MISSING  %s" % rel)
            bad += 1
        elif found[rel] != digest:
            print("  DIFFERS  %s" % rel)
            bad += 1
        else:
            print("  ok       %s" % rel)
    stale = sorted(set(found) - set(local))
    for rel in stale:
        print("  extra    %s (on the badge, not in the source tree)" % rel)
    if bad or stale:
        sys.exit("\n%d file(s) not verified, %d extra" % (bad, len(stale)))
    print("app on the badge matches the source tree (%d files)" % len(local))
    if not check_only:
        # The launcher scans /apps only at boot and on refresh; without this a first install is
        # invisible until a power-cycle.
        mpremote(port, "exec", "from mpos import AppManager; AppManager.refresh_apps()")


if __name__ == "__main__":
    main()
