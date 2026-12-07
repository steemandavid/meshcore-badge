"""Take a screenshot on a badge and fetch it as BMP and PNG, despite radio log lines.

    python3 tools/screenshot.py /dev/serial/by-id/<id> out      # -> out.bmp, out.png

The BMP (320x240, 230 KB) is sent as numbered base64 chunks; chunks that a log line of the
radio worker broke are fetched again. The file is removed from the badge afterwards.
Needs mpremote; the PNG needs Pillow.
"""
import re, subprocess, binascii, sys
B, out = sys.argv[1], sys.argv[2]
def run(code):
    return subprocess.run(["timeout", "120", "mpremote", "connect", B, "exec", code],
                          capture_output=True, text=True).stdout
run("import mpos; mpos.save_screenshot_bmp('/data/s.bmp')")
size = int(run("import os; print(os.stat('/data/s.bmp')[6])").split()[-1])
n = (size + 2999) // 3000
got = {}
for attempt in range(4):
    want = [i for i in range(n) if i not in got]
    if not want:
        break
    txt = run("import binascii\nf=open('/data/s.bmp','rb')\nfor i in %r:\n    f.seek(i*3000); print('@%%d@%%s@' %% (i, binascii.b2a_base64(f.read(3000)).decode().strip()))\nf.close()" % want)
    for m in re.finditer(r'@(\d+)@([A-Za-z0-9+/=]+)@', txt):
        try:
            got[int(m.group(1))] = binascii.a2b_base64(m.group(2))
        except Exception:
            pass
run("import os; os.remove('/data/s.bmp')")
data = b''.join(got[i] for i in range(n))
open(out + '.bmp', 'wb').write(data)
try:
    from PIL import Image
    Image.open(out + '.bmp').save(out + '.png')
except ImportError:
    pass
print(len(data), 'missing', [i for i in range(n) if i not in got])
