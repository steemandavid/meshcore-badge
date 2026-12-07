#!/usr/bin/env python3
"""Copy the app to a badge over USB and prove that every file arrived intact.

`mpremote fs cp -r` copies whatever is in the app folder, __pycache__ included, and says nothing
about whether the bytes on the badge are the bytes on disk. This uploads only the shippable
files, then hashes each of them ON the badge and compares with the local SHA-256.

The port must be a /dev/serial/by-id/ path: ttyACMx and ttyUSBx numbers are handed out in plug
order, so they point at another badge after a replug.

    python3 tools/deploy.py /dev/serial/by-id/<id> [--app be.steeman.meshcore] [--check-only]
                                        [--reboot]

The app keeps running while this copies files over it, so restart it afterwards, or pass
--reboot: that syncs the filesystem, resets the badge, waits for it to come back and verifies
the files a second time. The sync matters: a reset shortly after the copy, with the file
system not yet committed, has left a half-written .py on the badge (and an app that only
starts up to the point where the file ends). The launcher's app list is refreshed at the end,
so a newly installed app shows up without a power-cycle.
"""
import hashlib
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK = "MESHDEPLOY"
LINE = re.compile(r"^%s ([0-9a-f]{64}) (\S.*)$" % MARK)
TIMEOUT = 90

# Runs on the badge before anything is copied. The app's radio worker prints a line for every
# advert and packet it hears, on the same REPL output that mpremote's own data travels over: a
# print in the middle of a copy garbles the stream (seen as "SyntaxError", "could not enter raw
# repl", or a copy that never finishes). Stopping the worker makes the badge quiet; a reboot or
# a restart of the app starts it again.
QUIET_SCRIPT = """
import sys, time
# Whichever MeshCore manager is loaded (this app's modules were renamed once, so
# an older version on the badge may carry another name): stop its radio worker.
for name in list(sys.modules):
    cls = getattr(sys.modules[name], 'MeshCoreManager', None)
    if cls is None:
        continue
    try:
        cls.get_instance()._running = False
        print('radio worker of', name, 'stopped for the deploy')
    except Exception as e:
        print('could not stop', name, e)
time.sleep(0.5)          # let the worker leave its loop before the first copy
"""

# Runs on the badge after the copy: files of this app that the source tree no longer has (a
# renamed module, say) are removed. They would otherwise go on being imported by bare name.
PRUNE_SCRIPT = """
import os
keep = set(%r)
app = %r
for root, dirs, files in []:
    pass
def walk(d):
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        if n == "__pycache__":
            continue
        p = d + "/" + n
        if os.stat(p)[0] & 0x4000:
            walk(p)
        elif p[len(app) + 1:] not in keep:
            os.remove(p)
            print('removed stale', p[len(app) + 1:])
walk(app)
"""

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


def verify(port, appdir, files):
    """Hash every file on the badge and compare. Returns the number of problems."""
    remote_app = ":/apps/" + os.path.basename(appdir)
    local = {rel: hashlib.sha256(open(path, "rb").read()).hexdigest() for rel, path in files}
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
        print("\n%d file(s) not verified, %d extra" % (bad, len(stale)))
    else:
        print("app on the badge matches the source tree (%d files)" % len(local))
    return bad + len(stale)


def reboot_and_wait(port):
    """Sync, reset the badge, and wait until its REPL answers again."""
    mpremote(port, "exec", "import os, time\ntry:\n    os.sync()\nexcept Exception as e:\n"
             "    print('sync skipped:', e)\ntime.sleep_ms(500)\nimport machine\nmachine.reset()")
    print("rebooting, waiting for the badge")
    deadline = time.time() + 120
    while time.time() < deadline:
        time.sleep(3)
        if not os.path.exists(port):
            continue
        rc, out = mpremote(port, "exec", "print('up', __import__('time').ticks_ms() // 1000)")
        if rc == 0 and "up " in out:
            time.sleep(3)              # let the boot services get going before the app starts
            print("badge is back")
            return True
    print("the badge did not come back within 120 s")
    return False


def main():
    args = sys.argv[1:]
    app = "be.steeman.meshcore"
    check_only = False
    do_reboot = False
    if "--app" in args:
        i = args.index("--app")
        app = args[i + 1]
        del args[i:i + 2]
    if "--check-only" in args:
        args.remove("--check-only")
        check_only = True
    if "--reboot" in args:
        args.remove("--reboot")
        do_reboot = True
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

    if check_only:
        print("checking %s on the badge as %s" % (app, remote_app))
    else:
        print("deploying %s (%d files) to %s" % (app, len(files), port))
        rc, out = mpremote(port, "exec", QUIET_SCRIPT)
        if rc != 0:
            sys.exit("the badge did not answer the quiet-down step:\n" + out.strip()[-400:])
        # Every directory first (the app folder itself included), so a file copy never lands in
        # a folder that does not exist yet. mkdir fails when it already exists: fine.
        dirs = sorted({os.path.dirname(rel) for rel, _ in files})
        for d in [""] + [d for d in dirs if d]:
            mpremote(port, "fs", "mkdir", "%s/%s" % (remote_app, d) if d else remote_app)
        for rel, path in files:
            rc, out = mpremote(port, "fs", "cp", path, "%s/%s" % (remote_app, rel))
            if rc != 0:
                sys.exit("could not copy %s:\n%s" % (rel, out.strip()))

    if not check_only:
        # Files of earlier versions that no longer exist in the source tree (a renamed module):
        # left in place they go on being found by bare name.
        prune = PRUNE_SCRIPT % (sorted(rel for rel, _ in files), remote_app.lstrip(":"))
        rc, out = mpremote(port, "exec", prune)
        for line in out.splitlines():
            if line.startswith("removed stale"):
                print("  " + line)

    problems = verify(port, appdir, files)

    if not check_only and not problems:
        # The launcher scans /apps only at boot and on refresh; without this a first install is
        # invisible until a power-cycle.
        mpremote(port, "exec", "from mpos import AppManager; AppManager.refresh_apps()")

    if do_reboot and not problems:
        if reboot_and_wait(port):
            print("verifying again after the reboot")
            problems = verify(port, appdir, files)
            for _ in range(2):
                if not problems:
                    break
                # The radio worker runs again now, and one of its log lines can break the line
                # of a file's hash. A file that really differs differs again.
                print("checking once more (radio log lines can garble a hash line)")
                problems = verify(port, appdir, files)
    elif not problems:
        # No reboot: the old code keeps running, so give it its worker back if the service is on.
        mpremote(port, "exec", "import mcbadge_manager as mm\n"
                  "m = mm.MeshCoreManager.get_instance()\n"
                  "if m.is_service_enabled():\n    m.start()")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    main()
